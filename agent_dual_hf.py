import os
import torch
import json
import base64
import pyautogui
import time
import webbrowser
from io import BytesIO
from PIL import Image, ImageFile
import threading
import cv2
import numpy as np
import datetime
from transformers import AutoProcessor, AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
import torch
from smolagents import CodeAgent, Tool, Model
from smolagents.models import ChatMessage, MessageRole

# --- Configuration ---
VISION_MODEL_ID = "microsoft/Florence-2-base"
REASONING_MODEL_ID = "meta-llama/Llama-3.2-1B-Instruct"
HF_TOKEN = os.getenv("HF_TOKEN")

# --- Threading Lock for Screenshot Safety ---
screen_lock = threading.Lock()
ImageFile.LOAD_TRUNCATED_IMAGES = True

# --- 1. Vision Model Setup (Florence-2) ---
print(f"Initializing Vision Model ({VISION_MODEL_ID})...")
device = "cuda:0" if torch.cuda.is_available() else "cpu"
torch_dtype = torch.float16 if torch.cuda.is_available() else torch.float32


vision_model = AutoModelForCausalLM.from_pretrained(
    VISION_MODEL_ID, 
    torch_dtype=torch_dtype, 
    trust_remote_code=True,
).to(device)

vision_processor = AutoProcessor.from_pretrained(
    VISION_MODEL_ID, 
    trust_remote_code=True
)

# --- 2. Reasoning Model Setup (Llama 3.2) ---
print(f"Initializing Reasoning Model ({REASONING_MODEL_ID})...")
reasoning_tokenizer = AutoTokenizer.from_pretrained(
    REASONING_MODEL_ID,
    token=HF_TOKEN
)

# Optimize memory for the LLM
reasoning_quant_config = BitsAndBytesConfig(
    load_in_4bit=True,
    bnb_4bit_compute_dtype=torch.float16,
    bnb_4bit_quant_type="nf4",
)

reasoning_model = AutoModelForCausalLM.from_pretrained(
    REASONING_MODEL_ID,
    quantization_config=reasoning_quant_config,
    device_map="auto", # distinct from vision model if possible, or share GPU
    token=HF_TOKEN
)

# --- Screen Recording Helper ---
class ScreenRecorder:
    def __init__(self, filename="ui_session_recording.mp4", fps=10.0):
        self.filename = filename
        self.fps = fps
        self.recording = False
        self.thread = None
        try:
            screen_w, screen_h = pyautogui.size()
            self.screen_size = (screen_w, screen_h)
        except:
            self.screen_size = (1920, 1080)
            
        self.fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        self.out = None

    def start(self):
        if not self.recording:
            print(f"Starting screen recording: {self.filename}")
            self.recording = True
            self.out = cv2.VideoWriter(self.filename, self.fourcc, self.fps, self.screen_size)
            self.thread = threading.Thread(target=self._record, daemon=True)
            self.thread.start()

    def _record(self):
        interval = 1.0 / self.fps
        while self.recording:
            start_time = time.time()
            try:
                with screen_lock:
                    img = pyautogui.screenshot()
                frame = np.array(img)
                frame = cv2.cvtColor(frame, cv2.COLOR_RGB2BGR)
                if self.out:
                    self.out.write(frame)
            except Exception as e:
                print(f"Recording error: {e}")
            
            elapsed = time.time() - start_time
            sleep_time = max(0, interval - elapsed)
            time.sleep(sleep_time)

    def stop(self):
        if self.recording:
            print(f"Stopping screen recording. Saving to {self.filename}")
            self.recording = False
            if self.thread:
                self.thread.join()
            if self.out:
                self.out.release()
            return f"Recording saved to {self.filename}"
        return "No recording in progress."

recorder = ScreenRecorder()

# --- Custom Brain for Llama 3.2 ---
class LlamaBrain(Model):
    """Wrapper for Llama 3.2 to work with smolagents."""
    
    def __init__(self, model, tokenizer):
        super().__init__()
        self.model = model
        self.tokenizer = tokenizer
    
    def generate(self, messages, stop_sequences=None, grammar=None, **kwargs):
        # Convert smolagents messages to Llama chat format
        chat_messages = []
        
        # Add system prompt explicitly if not present
        has_system = any(
            (isinstance(m, ChatMessage) and m.role == MessageRole.SYSTEM) or 
            (isinstance(m, dict) and m.get("role") == "system") 
            for m in messages
        )
        
        if not has_system:
             chat_messages.append({
                "role": "system",
                "content": (
                    "You are a helpful UI testing assistant. "
                    "You must write valid Python code using the available tools to complete tasks. "
                    "Do NOT explain your code in markdown blocks, just write the code. "
                    "Always use print() to show what you see or decide."
                )
            })

        for msg in messages:
            role = "user"
            content = ""
            if isinstance(msg, ChatMessage):
                role = "user" if msg.role == MessageRole.USER else "assistant" if msg.role == MessageRole.ASSISTANT else "system"
                content = msg.content
            elif isinstance(msg, dict):
                role = msg.get("role", "user")
                content = msg.get("content", "")
            else:
                content = str(msg)
            
            chat_messages.append({"role": role, "content": content})

        # Apply formatting
        input_ids = self.tokenizer.apply_chat_template(
            chat_messages,
            add_generation_prompt=True,
            return_tensors="pt"
        ).to(self.model.device)

        terminators = [
            self.tokenizer.eos_token_id,
            self.tokenizer.convert_tokens_to_ids("<|eot_id|>")
        ]

        outputs = self.model.generate(
            **input_ids,
            max_new_tokens=40, # User snippet used 40, likely meant to be short but for agent we need more
            eos_token_id=terminators,
            do_sample=True,
            temperature=0.6,
            top_p=0.9
        )
            
        response = outputs[0][input_ids["input_ids"].shape[-1]:]
        response_text = self.tokenizer.decode(response, skip_special_tokens=True)
        
        return ChatMessage(role=MessageRole.ASSISTANT, content=response_text)

brain_model = LlamaBrain(reasoning_model, reasoning_tokenizer)

# --- Florence Perception Tool ---
class FlorencePerceptionTool(Tool):
    name = "perceive_screen"
    description = "Analyzes the current screen using Florence-2 vision model to identify UI elements, text, and layout."
    inputs = {
        "focus_area": {
            "type": "string", 
            "description": "Not used directly by Florence (it describes the whole image), but useful for logging intent.",
            "nullable": True
        }
    }
    output_type = "string"

    def forward(self, focus_area: str = "entire screen"):
        with screen_lock:
            image = pyautogui.screenshot()
            # Convert to RGB for Florence
            image = image.convert("RGB")

        # Florence-2 tasks: <OD> for Object Detection (locations), <MORE_DETAILED_CAPTION> for description
        # We'll use dense captioning or detailed caption to get a good sense of the UI
        task_prompt = "<MORE_DETAILED_CAPTION>"
        
        inputs = vision_processor(text=task_prompt, images=image, return_tensors="pt").to(device, torch_dtype)
        
        # Explicit generation parameters matching user snippet
        generated_ids = vision_model.generate(
            input_ids=inputs["input_ids"],
            pixel_values=inputs["pixel_values"],
            max_new_tokens=1024,
            do_sample=False,
            num_beams=3,
        )
            
        generated_text = vision_processor.batch_decode(generated_ids, skip_special_tokens=False)[0]
        parsed_answer = vision_processor.post_process_generation(
            generated_text, 
            task=task_prompt, 
            image_size=(image.width, image.height)
        )
        
        description = parsed_answer.get(task_prompt, generated_text)
        
        # Save screenshot
        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"screenshot_{timestamp}.png"
        image.save(filename)
        
        return f"UI Analysis ({focus_area}):\n{description}\n\n[Screenshot saved as {filename}]"

# --- Common Tools (Reused) ---
class NavigateTool(Tool):
    name = "navigate_to_url"
    description = "Opens the default web browser and navigates to the specified URL."
    inputs = {"url": {"type": "string", "description": "The URL to open."}}
    output_type = "string"

    def forward(self, url: str):
        if not url.startswith("http"):
            url = "https://" + url
        webbrowser.open(url)
        time.sleep(5) 
        return f"Successfully opened {url}"

class ClickTool(Tool):
    name = "click_at_position"
    description = "Clicks at a specific screen position."
    inputs = {
        "x": {"type": "integer", "description": "X coordinate"},
        "y": {"type": "integer", "description": "Y coordinate"}
    }
    output_type = "string"

    def forward(self, x: int, y: int):
        pyautogui.click(x, y)
        time.sleep(1)
        return f"Clicked at ({x}, {y})"

class TypeTool(Tool):
    name = "type_text"
    description = "Types text into the currently focused input field."
    inputs = {"text": {"type": "string", "description": "Text to type"}}
    output_type = "string"

    def forward(self, text: str):
        pyautogui.typewrite(text, interval=0.1)
        time.sleep(0.5)
        return f"Typed: {text}"

class ScrollTool(Tool):
    name = "scroll"
    description = "Scrolls the window up or down."
    inputs = {"direction": {"type": "string", "description": "'up' or 'down'"}}
    output_type = "string"

    def forward(self, direction: str):
        amount = 5 
        for _ in range(amount):
            pyautogui.scroll(1 if direction == "up" else -1)
            time.sleep(0.05)
        return f"Scrolled {direction}"

class ReportTool(Tool):
    name = "generate_report"
    description = "Saves content to a file."
    inputs = {
        "report_content": {"type": "string", "description": "Content"},
        "filename": {"type": "string", "description": "Filename"}
    }
    output_type = "string"

    def forward(self, report_content: str, filename: str = "ui_report.md"):
        with open(filename, "w") as f:
            f.write(report_content)
        return f"Saved to {filename}"

class ScreenRecorderTool(Tool):
    name = "screen_recorder"
    description = "Starts/stops recording."
    inputs = {"action": {"type": "string", "description": "'start' or 'stop'"}}
    output_type = "string"

    def forward(self, action: str):
        if "start" in action.lower():
            recorder.start()
            return "Started recording"
        elif "stop" in action.lower():
            return recorder.stop()
        return "Invalid action"

# --- Main Agent Setup ---
tools = [
    FlorencePerceptionTool(), 
    NavigateTool(), 
    ClickTool(), 
    TypeTool(), 
    ScrollTool(), 
    ReportTool(), 
    ScreenRecorderTool()
]

agent = CodeAgent(tools=tools, model=brain_model)

if __name__ == "__main__":
    target_url = "https://www.facebook.com/r.php?entry_point=login" 
    user_request = (
        "You are a UI Testing Agent using Dual Models (Florence-2 for Vision + Llama 3 for Reasoning).\n"
        "Your task is to test the Sign-Up process.\n"
        "\n"
        f"1. Start screen recording.\n"
        f"2. Navigate to {target_url}\n"
        f"3. Analyzes the screen using perceive_screen().\n"
        f"4. Create a bug report noting any issues seen.\n"
        f"5. Stop recording.\n"
        "\n"
        "Write python code to execute these steps sequentially."
    )
    print("Starting Dual-Model Agent...")
    agent.run(user_request)
