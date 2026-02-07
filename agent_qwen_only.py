import os
import torch
import json
import base64
import pyautogui
import time
import webbrowser
from io import BytesIO
from PIL import Image
import threading
import cv2
import numpy as np
import datetime
from transformers import AutoProcessor, AutoModelForImageTextToText, BitsAndBytesConfig
from smolagents import CodeAgent, Tool, Model
from smolagents.models import ChatMessage, MessageRole

# --- Configuration ---
MODEL_ID = "Qwen/Qwen2-VL-2B-Instruct"  
HF_TOKEN = os.getenv("HF_TOKEN")

# --- Threading Lock for Screenshot Safety ---
screen_lock = threading.Lock()
from PIL import ImageFile
ImageFile.LOAD_TRUNCATED_IMAGES = True

# --- Perception Setup (Unified Model) ---
print(f"Initializing Unified Qwen2-VL Engine ({MODEL_ID})...")
# Qwen2-VL uses dynamic resolution, we don't strictly enforce size here to allow it to resize smartly
# min_pixels and max_pixels can be passed to the processor call if needed
processor = AutoProcessor.from_pretrained(
    MODEL_ID, 
    use_fast=True, 
    trust_remote_code=True,
    token=HF_TOKEN
)

quantization_config = BitsAndBytesConfig(
    load_in_4bit=True,
    bnb_4bit_compute_dtype=torch.float16,
    bnb_4bit_use_double_quant=True,
    bnb_4bit_quant_type="nf4",
)

# Use strict device map to avoid "auto" overhead if possible, or fallback to auto
model = AutoModelForImageTextToText.from_pretrained(
    MODEL_ID,
    trust_remote_code=True,
    quantization_config=quantization_config,
    device_map={"": 0}, # Try to force all to GPU 0 to avoid CPU offload overhead/duplication
    token=HF_TOKEN
)

# --- Screen Recording Helper ---
class ScreenRecorder:
    def __init__(self, filename="ui_session_recording.mp4", fps=10.0):
        self.filename = filename
        self.fps = fps
        self.recording = False
        self.thread = None
        # Get screen size once
        try:
            screen_w, screen_h = pyautogui.size()
            self.screen_size = (screen_w, screen_h)
        except:
            self.screen_size = (1920, 1080) # Fallback
            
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

# --- Unified Qwen Model Wrapper for Agent Reasoning ---
class QwenVLBrain(Model):
    """Custom Model class wrapping the loaded Qwen2-VL instance for agent reasoning."""
    
    def __init__(self, model, processor):
        super().__init__()
        self.model = model
        self.processor = processor
    
    def generate(self, messages, stop_sequences=None, grammar=None, **kwargs):
        """Interact with the local Qwen2-VL model."""
        # Convert smolagents messages to Qwen format
        # Qwen2-VL expects: [{"role": "user", "content": [...]}, ...]
        qwen_messages = []
        
        # Add a System Prompt to guide the model to write valid code
        system_prompt = (
            "You are a Python coding assistant that helps with UI testing. "
            "You have access to tools that you must use to complete the task. "
            "You MUST write valid Python code to use these tools. "
            "Do NOT use variables that you haven't defined. "
            "Do NOT begin your code with ```python or similar, just write the code. "
            "Use print() to output information. "
            "EXAMPLE USAGE:\n"
            "screen_recorder(action='start')\n"
            "navigate_to_url(url='https://example.com')\n"
            "description = perceive_screen(focus_area='login form')\n"
            "print(description)\n"
            "generate_report(report_content=description, filename='report.md')\n"
            "screen_recorder(action='stop')"
        )
        
        qwen_messages.append({
            "role": "system",
            "content": [{"type": "text", "text": system_prompt}]
        })
        
        for msg in messages:
            role = "user"
            if isinstance(msg, ChatMessage):
                if msg.role == MessageRole.USER:
                    role = "user"
                elif msg.role == MessageRole.ASSISTANT:
                    role = "assistant"
                elif msg.role == MessageRole.SYSTEM:
                    role = "system"
                    
                content = msg.content
            elif isinstance(msg, dict):
                role = msg.get("role", "user")
                content = msg.get("content", "")
            else:
                content = str(msg)

            # Important: Format content correctly for Qwen2-VL
            # If it's just text
            qwen_messages.append({
                "role": role,
                "content": [{"type": "text", "text": content}]
            })

        # Apply chat template
        text = self.processor.apply_chat_template(
            qwen_messages, 
            tokenize=False, 
            add_generation_prompt=True
        )
        
        # Prepare inputs
        # Note: If passing images during reasoning (e.g. initial screenshot), they need to be handled here.
        # But commonly the agent just sees text from tool outputs.
        # If no images are present in the reasoning context, we pass only text.
        
        inputs = self.processor(
            text=[text], 
            padding=True, 
            return_tensors="pt"
        ).to(self.model.device)

        # Generate
        with torch.no_grad():
            output_ids = self.model.generate(
                **inputs, 
                max_new_tokens=512,  # Give it enough space for reasoning & code
                do_sample=True,
                temperature=0.7
            )
            
        generated_ids = output_ids[0][len(inputs.input_ids[0]):]
        response_text = self.processor.decode(generated_ids, skip_special_tokens=True).strip()
        
        return ChatMessage(role=MessageRole.ASSISTANT, content=response_text)

brain_model = QwenVLBrain(model, processor)

# --- Perception Tool (Uses SAME model instance) ---
class ScreenPerceptionTool(Tool):
    name = "perceive_screen"
    description = "Uses local UI-TARS to analyze the current screen. Focus on sign-up forms, buttons, input fields, error messages, and potential usability issues or bugs."
    inputs = {
        "focus_area": {
            "type": "string", 
            "description": "Optional: What specific part to analyze (e.g. 'sign-up form', 'error messages', 'submit button').",
            "nullable": True
        }
    }
    output_type = "string"

    def forward(self, focus_area: str = "entire screen"):
        with screen_lock:
            image = pyautogui.screenshot()
        
        prompt = (
            f"Analyze the {focus_area} in this screenshot with focus on sign-up process. "
            "Look for: 1. Form fields and their labels, 2. Buttons and their visibility, "
            "3. Error messages or validation feedback, 4. Accessibility issues (contrast, size), "
            "5. Any UI bugs or inconsistencies, 6. Ease of use for new users. "
            "Describe what you see and note any potential problems."
        )
        
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "image", "image": image},
                    {"type": "text", "text": prompt}
                ]
            }
        ]

        text = processor.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
        inputs = processor(text=[text], images=[image], return_tensors="pt").to(model.device)

        with torch.no_grad():
            output_ids = model.generate(**inputs, max_new_tokens=400)
            
        generated_ids = output_ids[0][len(inputs.input_ids[0]):]
        description = processor.decode(generated_ids, skip_special_tokens=True).strip()
        
        # Save screenshot
        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"screenshot_{timestamp}.png"
        image.save(filename)
        
        return f"{description}\n\n[Screenshot saved as {filename}]"

# --- Navigation & Control Tools ---
class NavigateTool(Tool):
    name = "navigate_to_url"
    description = "Opens the default web browser and navigates to the specified URL."
    inputs = {"url": {"type": "string", "description": "The URL to open."}}
    output_type = "string"

    def forward(self, url: str):
        if not url.startswith("http"):
            url = "https://" + url
        webbrowser.open(url)
        time.sleep(5) # Give it time to load
        return f"Successfully opened {url} in browser."

class ClickTool(Tool):
    name = "click_at_position"
    description = "Clicks at a specific screen position. Use after perceiving the screen to identify where to click."
    inputs = {
        "x": {"type": "integer", "description": "X coordinate to click"},
        "y": {"type": "integer", "description": "Y coordinate to click"}
    }
    output_type = "string"

    def forward(self, x: int, y: int):
        pyautogui.click(x, y)
        time.sleep(1)
        return f"Clicked at position ({x}, {y})"

class TypeTool(Tool):
    name = "type_text"
    description = "Types text into the currently focused input field. Click on an input field first before using this."
    inputs = {
        "text": {"type": "string", "description": "The text to type"}
    }
    output_type = "string"

    def forward(self, text: str):
        pyautogui.typewrite(text, interval=0.1)
        time.sleep(0.5)
        return f"Typed: {text}"

class ScrollTool(Tool):
    name = "scroll"
    description = "Scrolls the current window up or down by one page."
    inputs = {
        "direction": {"type": "string", "description": "Direction to scroll: 'up' or 'down'."}
    }
    output_type = "string"

    def forward(self, direction: str):
        # Simplified scrolling: fixed amount (roughly one page)
        amount = 8 
        step_size = 1
        steps = amount // step_size
        val = step_size if direction == "up" else -step_size
        
        for _ in range(steps):
            pyautogui.scroll(val)
            time.sleep(0.05)
            
        return f"Scrolled {direction} by one page."

class ReportTool(Tool):
    name = "generate_report"
    description = "Saves the UI analysis report to a local file."
    inputs = {
        "report_content": {"type": "string", "description": "The markdown content of the report."},
        "filename": {
            "type": "string", 
            "description": "Name of the file (e.g. 'ui_report.md').",
            "nullable": True
        }
    }
    output_type = "string"

    def forward(self, report_content: str, filename: str = "ui_report.md"):
        # Automatically wrap the report with a session recording mention if it exists
        if os.path.exists(recorder.filename):
            report_content += f"\n\n## Session Recording\nA video recording of this session is available at: `{recorder.filename}`"
            
        with open(filename, "w") as f:
            f.write(report_content)
        return f"Report saved to {filename}"

class ScreenRecorderTool(Tool):
    name = "screen_recorder"
    description = "Starts or stops a screen recording of the session."
    inputs = {
        "action": {
            "type": "string",
            "description": "Action to perform: 'start' or 'stop'."
        }
    }
    output_type = "string"

    def forward(self, action: str):
        if "start" in action.lower():
            recorder.start()
            return "Screen recording started."
        elif "stop" in action.lower():
            return recorder.stop()
        else:
            return "Invalid action. Use 'start' or 'stop'."

# --- Initialize Qwen-Only Agent ---
tools = [ScreenPerceptionTool(), NavigateTool(), ClickTool(), TypeTool(), ScrollTool(), ReportTool(), ScreenRecorderTool()]

# Using QwenVLBrain which wraps our local model
agent = CodeAgent(tools=tools, model=brain_model)

if __name__ == "__main__":
    target_url = "https://www.facebook.com/r.php?entry_point=login" 
    user_request = (
        "You are a SIGN-UP PROCESS TESTING AGENT running entirely locally on Qwen2-VL. Your mission is to find bugs and rate the ease of signing up.\n"
        "\n"
        "AVAILABLE TOOLS:\n"
        "1. perceive_screen(focus_area) - Analyzes the screen for sign-up forms, buttons, errors, and usability issues\n"
        "2. navigate_to_url(url) - Opens a URL in the browser\n"
        "3. click_at_position(x, y) - Clicks at specific coordinates (use after perceiving to find clickable elements)\n"
        "4. type_text(text) - Types text into focused input fields\n"
        "5. scroll(direction) - Scrolls up or down\n"
        "6. generate_report(report_content, filename) - Saves your findings to a markdown report\n"
        "7. screen_recorder(action) - Records the testing session\n"
        "\n"
        "YOUR MISSION - SIGN-UP PROCESS TESTING:\n"
        f"1. Start screen recording\n"
        f"2. Navigate to {target_url}\n"
        f"3. Find and analyze the sign-up button/link using perceive_screen\n"
        f"4. Look for the following BUGS and ISSUES:\n"
        f"   - Missing or unclear labels on form fields\n"
        f"   - Poor error messages or validation feedback\n"
        f"   - Buttons that are hard to see or click\n"
        f"   - Confusing layout or flow\n"
        f"   - Accessibility problems (low contrast, small text)\n"
        f"   - Any broken UI elements\n"
        f"5. Rate the EASE OF SIGN-UP on these criteria:\n"
        f"   - Clarity: Are instructions clear?\n"
        f"   - Simplicity: How many steps? Is it overwhelming?\n"
        f"   - Visual Design: Is it inviting and professional?\n"
        f"   - Error Handling: Are errors helpful?\n"
        f"   - Accessibility: Can everyone use it easily?\n"
        f"6. Create a comprehensive BUG REPORT with:\n"
        f"   - List of bugs found (with screenshot references)\n"
        f"   - Usability score (1-10) for each criterion\n"
        f"   - Overall ease-of-sign-up rating (1-10)\n"
        f"   - Recommendations for improvement\n"
        f"7. Stop screen recording\n"
        "\n"
        "IMPORTANT: Take multiple screenshots at different stages. Be thorough in finding issues! "
        "Think step-by-step and use the tools provided."
    )
    print(f"Agent starting task: {user_request}")
    agent.run(user_request)
