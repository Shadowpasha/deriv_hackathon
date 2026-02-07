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
import requests

# --- Configuration ---
MODEL_ID = "Qwen/Qwen2-VL-2B-Instruct"  # For UI-TARS perception only
OPENROUTER_API_KEY = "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"
OPENROUTER_MODEL = "stepfun/step-3.5-flash:free"  # You can change this to any OpenRouter model

# --- Threading Lock for Screenshot Safety ---
screen_lock = threading.Lock()

# --- Perception Setup (Local UI-TARS) ---
print("Initializing local UI-TARS Perception Engine (4-bit)...")
processor = AutoProcessor.from_pretrained(
    MODEL_ID, 
    use_fast=False, 
    trust_remote_code=True,
    size={"shortest_edge": 224, "longest_edge": 224}
)

quantization_config = BitsAndBytesConfig(
    load_in_4bit=True,
    bnb_4bit_compute_dtype=torch.float16,
    bnb_4bit_use_double_quant=True,
    bnb_4bit_quant_type="nf4",
)

model = AutoModelForImageTextToText.from_pretrained(
    MODEL_ID,
    trust_remote_code=True,
    quantization_config=quantization_config,
    device_map="auto"
)

# --- Screen Recording Helper ---
class ScreenRecorder:
    def __init__(self, filename="ui_session_recording.mp4", fps=10.0):
        self.filename = filename
        self.fps = fps
        self.recording = False
        self.thread = None
        # Get screen size once
        screen_w, screen_h = pyautogui.size()
        self.screen_size = (screen_w, screen_h)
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
            with screen_lock:
                img = pyautogui.screenshot()
            frame = np.array(img)
            frame = cv2.cvtColor(frame, cv2.COLOR_RGB2BGR)
            if self.out:
                self.out.write(frame)
            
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

# --- OpenRouter Model for Agent Reasoning ---
class OpenRouterModel(Model):
    """Custom Model class for OpenRouter API integration."""
    
    def __init__(self, api_key: str, model_id: str = "anthropic/claude-3.5-sonnet"):
        self.api_key = api_key
        self.model_id = model_id
        self.api_url = "https://openrouter.ai/api/v1/chat/completions"
    
    def generate(self, messages, stop_sequences=None, grammar=None, **kwargs):
        """Send messages to OpenRouter and return a ChatMessage response."""
        # Convert smolagents messages to OpenRouter format
        formatted_messages = []
        for msg in messages:
            if isinstance(msg, ChatMessage):
                role = "user" if msg.role == MessageRole.USER else "assistant" if msg.role == MessageRole.ASSISTANT else "system"
                formatted_messages.append({"role": role, "content": msg.content})
            elif isinstance(msg, dict):
                formatted_messages.append(msg)
        
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }
        
        payload = {
            "model": self.model_id,
            "messages": formatted_messages
        }
        
        if stop_sequences:
            payload["stop"] = stop_sequences
        
        response = requests.post(self.api_url, headers=headers, json=payload)
        response.raise_for_status()
        
        result = response.json()
        content = result["choices"][0]["message"]["content"]
        
        # Return a ChatMessage object as expected by smolagents
        return ChatMessage(role=MessageRole.ASSISTANT, content=content)

brain_model = OpenRouterModel(
    api_key=OPENROUTER_API_KEY,
    model_id=OPENROUTER_MODEL
)

# --- Perception Tool ---
class ScreenPerceptionTool(Tool):
    name = "perceive_screen"
    description = "Uses local UI-TARS to analyze the current screen. Returns a description of UI quality, layout, and visible elements."
    inputs = {
        "focus_area": {
            "type": "string", 
            "description": "Optional: What specific part of the UI to look at (e.g. 'navigation bar', 'footer').",
            "nullable": True
        }
    }
    output_type = "string"

    def forward(self, focus_area: str = "entire screen"):
        with screen_lock:
            image = pyautogui.screenshot()
        
        prompt = (
            f"Describe the UI of the {focus_area} in this screenshot. "
            "Rate it based on: 1. Visual Appeal, 2. Layout Clarity, 3. Accessibility (text contrast, button size). "
            "Note any specific interactive elements you see."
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

class ScrollTool(Tool):
    name = "scroll"
    description = "Scrolls the current window up or down by one page."
    inputs = {
        "direction": {"type": "string", "description": "Direction to scroll: 'up' or 'down'."}
    }
    output_type = "string"

    def forward(self, direction: str):
        # Simplified scrolling: fixed amount (roughly one page)
        # We use a balance of speed and smoothness to avoid agent timeouts.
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
        if action.lower() == "start":
            recorder.start()
            return "Screen recording started."
        elif action.lower() == "stop":
            return recorder.stop()
        else:
            return "Invalid action. Use 'start' or 'stop'."

# --- Initialize Hybrid Agent ---
tools = [ScreenPerceptionTool(), NavigateTool(), ScrollTool(), ReportTool(), ScreenRecorderTool()]
agent = CodeAgent(tools=tools, model=brain_model)

if __name__ == "__main__":
    target_url = "https://www.facebook.com/reg/" # Example
    user_request = (
        "You are a UI analysis agent with the following tools at your disposal:\n"
        "\n"
        "AVAILABLE TOOLS:\n"
        "1. perceive_screen(focus_area) - Uses local UI-TARS vision model to analyze the current screen and describe UI quality, layout, and elements\n"
        "2. navigate_to_url(url) - Opens a URL in the default web browser\n"
        "3. scroll(direction) - Scrolls the current window up or down by one page (direction: 'up' or 'down')\n"
        "4. generate_report(report_content, filename) - Saves a markdown report to a file\n"
        "5. screen_recorder(action) - Starts or stops screen recording (action: 'start' or 'stop')\n"
        "\n"
        "YOUR TASK:\n"
        f"1. Start the screen recorder.\n"
        f"2. Go to {target_url}.\n"
        f"3. Explore the landing page by scrolling.\n"
        f"4. Analyze the UI quality using your perception tool (this will take screenshots).\n"
        f"5. Write a comprehensive markdown report. In your report, mention the saved screenshots and include them as image links if you remember their names.\n"
        f"6. Stop the screen recorder.\n"
        "\n"
        "Act as if you are an old person with very few interactions with technology."
    )
    print(f"Agent starting task: {user_request}")
    agent.run(user_request)
