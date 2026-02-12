import os
import json
import base64
import time
import requests
from io import BytesIO
from PIL import Image
import threading
import random
import string
import signal
import sys
from datetime import datetime
import queue
import torch
import torchvision.transforms as T
from torchvision.transforms.functional import InterpolationMode
from transformers import AutoTokenizer, AutoProcessor, BitsAndBytesConfig, Qwen3VLForConditionalGeneration
from smolagents import CodeAgent, Tool, Model
from smolagents.models import ChatMessage, MessageRole
from playwright.sync_api import sync_playwright
from PIL import ImageFile
from plyer import notification
try:
    from qwen_vl_utils import process_vision_info
except ImportError:
    process_vision_info = None

ImageFile.LOAD_TRUNCATED_IMAGES = True

DEFAULT_TARGET_URL = "https://home.deriv.com/dashboard/signup-email?residence=aw&utm_source="

print("Initializing Unified Qwen3-VL-2B-Thinking (Reasoning + Vision)...")
device = "cuda:0" if torch.cuda.is_available() else "cpu"
# Qwen3-VL-FP8 usually wants bfloat16 for computation
torch_dtype = torch.bfloat16 if torch.cuda.is_available() else torch.float32

# Global model instance shared between reasoning and vision tool
model = None
processor = None

def load_brain():
    global model, processor
    try:
        model_id = "Qwen/Qwen3-VL-2B-Thinking"
        print(f"Loading {model_id}...")
        
        from transformers import AutoConfig
        config = AutoConfig.from_pretrained(model_id, trust_remote_code=True)
        config.tie_word_embeddings = False
        
        processor = AutoProcessor.from_pretrained(model_id, trust_remote_code=True)
        # Use specific Qwen3 class for generation
        model = Qwen3VLForConditionalGeneration.from_pretrained(
            model_id,
            config=config,
            torch_dtype=torch_dtype,
            device_map="auto",
            trust_remote_code=True
        ).eval()
        print(f"Brain Ready (BF16) on {device}")
    except Exception as e:
        print(f"Brain Loading Error: {e}")
        import traceback
        traceback.print_exc()

class UnifiedQwenVLModel(Model):
    """
    Unified model class that uses Qwen3-VL-Thinking for both reasoning 
    and perception.
    """
    def __init__(self, model_id: str = "Qwen/Qwen3-VL-2B-Thinking-FP8"):
        self.model_id = model_id

    def generate(self, messages, stop_sequences=None, grammar=None, **kwargs):
        if not model or not processor:
            return ChatMessage(role=MessageRole.ASSISTANT, content="ERROR: Model not loaded.")
        
        # Convert smolagents messages to Qwen3-VL format
        qwen_messages = []
        for msg in messages:
            role = "user" if msg.role in [MessageRole.USER, MessageRole.SYSTEM] else "assistant"
            content = msg.content
            if isinstance(content, list):
                # Handle multi-modal content parts from smolagents
                parts = []
                for part in content:
                    if isinstance(part, dict):
                        if "image" in part or ("type" in part and part["type"] == "image"):
                            img_data = part.get("image") or part.get("image_url")
                            parts.append({"type": "image", "image": img_data})
                        elif "text" in part or ("type" in part and part["type"] == "text"):
                            parts.append({"type": "text", "text": part.get("text") or part.get("content")})
                    else:
                        parts.append({"type": "text", "text": str(part)})
                qwen_messages.append({"role": role, "content": parts})
            else:
                qwen_messages.append({"role": role, "content": [{"type": "text", "text": str(content)}]})

        # Apply chat template
        text = processor.apply_chat_template(qwen_messages, tokenize=False, add_generation_prompt=True)
        
        # Prepare multimodal inputs using qwen_vl_utils
        if process_vision_info:
            image_inputs, video_inputs, _ = process_vision_info(qwen_messages, return_video_kwargs=True)
        else:
            image_inputs, video_inputs = None, None
        
        inputs = processor(
            text=[text],
            images=image_inputs,
            videos=video_inputs,
            padding=True,
            return_tensors="pt",
        ).to(device)

        with torch.no_grad():
            generated_ids = model.generate(
                **inputs,
                max_new_tokens=kwargs.get("max_new_tokens", 8192), 
                do_sample=False,
                temperature=0.0
            )
            generated_ids_trimmed = [
                out_ids[len(in_ids):] for in_ids, out_ids in zip(inputs.input_ids, generated_ids)
            ]
            response = processor.batch_decode(
                generated_ids_trimmed, skip_special_tokens=False, clean_up_tokenization_spaces=False
            )[0]
        
        print(f"\n--- RAW MODEL OUTPUT ---\n{response}\n------------------------\n")
        
        # Clean up <|endoftext|> or other tokens if they appear in text
        response = response.replace("<|endoftext|>", "").replace("<|file_separator|>", "").replace("<|im_end|>", "")
        
        return ChatMessage(role=MessageRole.ASSISTANT, content=response.strip())

USER_PROFILES = {
    "VERY_INEXPERIENCED": {
        "name": "Doris (Retired Librarian)",
        "tech_level": "Very Low",
        "description": "72yo, cautious, needs clear labels. Focus on clarity/font size.",
        "behavior": "Slow, thorough, confused by icons without labels."
    },
    "AVERAGE": {
        "name": "Mark (Retail Manager)",
        "tech_level": "Moderate",
        "description": "35yo, knows banking/social media. Wants efficiency.",
        "behavior": "Practical, uses common paths. Impatient with bugs."
    },
    "TECH_SAVVY": {
        "name": "Alex (Software Engineer)",
        "tech_level": "High",
        "description": "24yo, engineer, impatient. Notices technical debt and polish.",
        "behavior": "Fast, looks for shortcuts, expects pro animations."
    }
}

class PlaywrightBridge:
    def __init__(self, target_url, device_name="iPhone 12", browser_type="Chrome", resolution="390x844", extension_path="chromium/", record_video_dir="recordings/"):
        self.target_url = target_url
        self.device_name = device_name
        self.browser_type = browser_type.lower()
        self.resolution = resolution
        self.record_video_dir = record_video_dir
        
        script_dir = os.path.dirname(os.path.abspath(__file__))
        self.extension_path = os.path.join(script_dir, extension_path) if not os.path.isabs(extension_path) else extension_path
        
        self.cmd_queue = queue.Queue()
        self.initialized = threading.Event()
        self.thread = threading.Thread(target=self._run_loop, daemon=True)
        self.thread.start()

    def _run_loop(self):
        extension_path = os.path.abspath(self.extension_path)
        with sync_playwright() as p:
            target_engine = self.browser_type.lower()
            if "firefox" in target_engine: browser_engine = p.firefox
            elif any(x in target_engine for x in ["safari", "webkit"]): browser_engine = p.webkit
            else: browser_engine = p.chromium

            launch_args = []
            launch_args.extend([
                "--no-sandbox", "--disable-setuid-sandbox",
                f"--disable-extensions-except={extension_path}",
                f"--load-extension={extension_path}",
                "--disable-dev-shm-usage",
                "--disable-gpu",
                "--disable-software-rasterizer"
            ])
            
            device_config = p.devices[self.device_name].copy() if self.device_name in p.devices else {}
            if "x" in self.resolution:
                try:
                    w, h = map(int, self.resolution.split("x"))
                    device_config["viewport"] = {"width": w, "height": h}
                except: pass

            device_config.pop("default_browser_type", None)
            user_data_dir = os.path.join(CURRENT_RUN_DIR, "user_data")
            if not os.path.exists(user_data_dir): os.makedirs(user_data_dir)

            context = browser_engine.launch_persistent_context(
                user_data_dir, headless=False, args=launch_args,
                record_video_dir=self.record_video_dir, **device_config
            )
            page = context.pages[0] if context.pages else context.new_page()
            try:
                page.goto(self.target_url, timeout=45000)
                page.wait_for_load_state("load", timeout=20000)
            except: pass
            
            time.sleep(5)
            self.page = page
            self.viewport_size = page.viewport_size or {"width": 390, "height": 844}
            self.initialized.set()

            while True:
                cmd_func, args, kwargs, result_queue = self.cmd_queue.get()
                if cmd_func is None: break
                try:
                    res = cmd_func(self.page, *args, **kwargs)
                    result_queue.put((True, res))
                except Exception as e:
                    result_queue.put((False, str(e)))
            context.close()

    def run_command(self, func, *args, **kwargs):
        self.initialized.wait()
        res_q = queue.Queue()
        self.cmd_queue.put((func, args, kwargs, res_q))
        success, result = res_q.get()
        if not success: raise Exception(f"Playwright Task Error: {result}")
        return result

    def shutdown(self):
        self.cmd_queue.put((None, None, None, None))
        self.thread.join(timeout=5)

BRIDGE = None

class ScreenPerceptionTool(Tool):
    name = "perceive_screen"
    description = "UI RATING tool. Analyzes screen visuals via Unified Qwen3-VL-2B."
    inputs = {"focus_area": {"type": "string", "description": "Element/area to evaluate."}}
    output_type = "string"

    def forward(self, focus_area: str):
        def get_screen_data(p): return p.screenshot(), p.viewport_size
        screenshot_bytes, v_size = BRIDGE.run_command(get_screen_data)
        
        image = Image.open(BytesIO(screenshot_bytes)).convert("RGB")
        # Prepare multimodal message
        msgs = [{"role": "user", "content": [{"type": "image", "image": image}, {"type": "text", "text": f"Analyze the focus area: {focus_area}. Describe what you see."}]}]
        text = processor.apply_chat_template(msgs, tokenize=False, add_generation_prompt=True)
        
        if process_vision_info:
            image_inputs, video_inputs, _ = process_vision_info(msgs, return_video_kwargs=True)
        else:
            image_inputs, video_inputs = [image], None
        
        inputs = processor(
            text=[text],
            images=image_inputs,
            videos=video_inputs,
            padding=True,
            return_tensors="pt",
        ).to(device)

        with torch.no_grad():
            generated_ids = model.generate(**inputs, max_new_tokens=512)
            generated_ids_trimmed = [out_ids[len(in_ids):] for in_ids, out_ids in zip(inputs.input_ids, generated_ids)]
            desc = processor.batch_decode(generated_ids_trimmed, skip_special_tokens=True, clean_up_tokenization_spaces=False)[0]

        screenshots_dir = os.path.join(CURRENT_RUN_DIR, "screenshots")
        if not os.path.exists(screenshots_dir): os.makedirs(screenshots_dir)
        file_path = os.path.join(screenshots_dir, f"screenshot_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png")
        with open(file_path, "wb") as f: f.write(screenshot_bytes)
        
        global SCREENSHOT_LIST
        SCREENSHOT_LIST.append({"path": file_path, "focus": focus_area, "timestamp": datetime.now().strftime('%Y-%m-%d %H:%M:%S')})
        
        return f"Viewport: {v_size['width']}x{v_size['height']}\nVisuals: {desc}\n[Saved: {os.path.basename(file_path)}]"

class ClickTool(Tool):
    name = "click_at_position"
    description = "Clicks at pixel coordinates."
    inputs = {
        "x": {"type": "integer", "description": "X coordinate in pixels"},
        "y": {"type": "integer", "description": "Y coordinate in pixels"}
    }
    output_type = "string"
    def forward(self, x, y):
        BRIDGE.run_command(lambda p: p.mouse.click(x, y))
        time.sleep(1)
        return f"Clicked ({x}, {y})."

class TypeTool(Tool):
    name = "type_text"
    description = "Types text."
    inputs = {"text": {"type": "string", "description": "The text to type"}}
    output_type = "string"
    def forward(self, text):
        BRIDGE.run_command(lambda p: p.keyboard.type(text, delay=50))
        return f"Typed: {text}"

class PressKeyTool(Tool):
    name = "press_key"
    description = "Presses a key (Enter, Tab, etc)."
    inputs = {"key": {"type": "string", "description": "The key to press"}}
    output_type = "string"
    def forward(self, key):
        BRIDGE.run_command(lambda p: p.keyboard.press(key))
        return f"Pressed: {key}"

class ScrollTool(Tool):
    name = "scroll_page"
    description = "Scrolls by 500px."
    inputs = {"direction": {"type": "string", "description": "up or down"}}
    output_type = "string"
    def forward(self, direction):
        amt = 500 if direction == "down" else -500
        BRIDGE.run_command(lambda p: p.mouse.wheel(0, amt))
        return f"Scrolled {direction}."

class IdentifyWebsiteTool(Tool):
    name = "identify_website"
    description = "DUMPS DOM BUTTONS/FIELDS. ALWAYS CALL THIS FIRST on new screens."
    inputs = {}
    output_type = "string"
    def forward(self):
        items = BRIDGE.run_command(lambda p: p.evaluate("() => Array.from(document.querySelectorAll('button, input, a, select')).map(el => ({name: el.innerText || el.placeholder || el.name || 'unnamed', x: Math.round(el.getBoundingClientRect().left), y: Math.round(el.getBoundingClientRect().top)}))"))
        res = "Interactive Elements Found:\n"
        for i in items[:20]: res += f"- {i['name']}: ({i['x']}, {i['y']})\n"
        return res

class TempMailTool(Tool):
    name = "temp_mail"
    description = "Checks email."
    inputs = {"action": {"type": "string", "description": "get_email or check_inbox"}}
    output_type = "string"
    def forward(self, action):
        return "example@temp.com" if action == "get_email" else "Verification code: 123456"

class AddToReportTool(Tool):
    name = "add_to_report"
    description = "Adds finding to report."
    inputs = {"content": {"type": "string", "description": "The markdown content to add"}}
    output_type = "string"
    def forward(self, content):
        REPORT_BUFFER.append(content)
        return "Added to report."

class FinalizeReportTool(Tool):
    name = "finalize_report"
    description = "Finishes testing."
    inputs = {}
    output_type = "string"
    def forward(self):
        report_path = os.path.join(CURRENT_RUN_DIR, "report.md")
        with open(report_path, "w") as f:
            f.write("# UI RATER REPORT\n\n" + "\n\n".join(REPORT_BUFFER))
        return f"Report finalized at {report_path}"

class DesktopNotificationTool(Tool):
    name = "send_notification"
    description = "Sends desktop alert."
    inputs = {"msg": {"type": "string", "description": "The message to notify"}}
    output_type = "string"
    def forward(self, msg):
        notification.notify(title="Agent Alert", message=msg)
        return "Notified."

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
RUNS_DIR = os.path.join(ROOT_DIR, "runs")
CURRENT_RUN_DIR = None
REPORT_BUFFER = []
SCREENSHOT_LIST = []

def run_agent(profile_key, target_url=None):
    global CURRENT_RUN_DIR, BRIDGE
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    CURRENT_RUN_DIR = os.path.join(RUNS_DIR, timestamp)
    os.makedirs(CURRENT_RUN_DIR, exist_ok=True)
    
    BRIDGE = PlaywrightBridge(target_url or DEFAULT_TARGET_URL)
    load_brain()
    
    brain = UnifiedQwenVLModel()
    tools = [ScreenPerceptionTool(), ClickTool(), TypeTool(), PressKeyTool(), ScrollTool(), IdentifyWebsiteTool(), TempMailTool(), AddToReportTool(), FinalizeReportTool(), DesktopNotificationTool()]
    agent = CodeAgent(tools=tools, model=brain, max_steps=50, verbosity_level=2)
    
    profile = USER_PROFILES[profile_key]
    mission = (
    f"YOU ARE TESTING AS THE FOLLOWING USER PROFILE:\n{profile_info}\n\n"
        "You are a SIGN-UP TESTING AGENT using a DOM-FIRST strategy with VISION backup.\n"
        f"TARGET URL: {current_url}\n\n"
        "USER-SPECIFIED FOCUS AREAS (CRITICAL):\n"
        f"UX FLOWS TO TEST:\n{ux_reqs_str or '- Sign-up flow (General)'}\n"
        f"UI CONSISTENCY CHECKS:\n{ui_reqs_str or '- General UI Consistency'}\n\n"
        f"START YOUR REPORT WITH THIS EXACT HEADER:\n{report_header}\n\n"
        "MISSION:\n"
        "1. **ONE STEP AT A TIME**: Execute exactly ONE tool per turn.\n"
        "2. **DOM-FIRST STRATEGY (CRITICAL)**: ALWAYS call `identify_website()` FIRST on every screen. This gives you pixel coordinates for buttons and fields.\n"
        "3. **USE COORDINATES FROM DOM**: When clicking buttons or fields, ALWAYS use the exact pixel coordinates from `identify_website()` output.\n"
        "4. **VISION ONLY FOR NEW SCREENS**: Call `perceive_screen` ONLY when you reach a completely NEW screen (after navigation/click). Use it ONCE per new screen for visual assessment, then rely on DOM coordinates.\n"
        "5. **NEVER use perceive_screen for clicking**: The DOM gives you exact coordinates - use those with `click_at_position(x, y)`.\n"
        "6. **TRADITIONAL SIGN-UP**: Always use the email flow. NEVER social logins.\n"
        "7. **EMAIL VERIFICATION**: Use `temp_mail` for addresses and codes.\n"
        "8. **REQUIRED REPORT SECTIONS**: While testing, gather data for these specific areas:\n"
        "   - **UI Consistency**: Note colors, typography, spacing, alignment, icons, branding consistency\n"
        "   - **Accessibility**: Check color contrast, text readability, keyboard navigation, focus states, ARIA labels\n"
        "   - **Interactions**: Document button feedback, form behavior, loading states, animations\n"
        "   - **Responsiveness**: Test mobile layout, scaling, viewport adaptation\n"
        "   - **Issues**: Record any bugs, errors, missing features, or UX problems with severity (High/Medium/Low)\n"
        "8. **SUGGESTIONS vs ISSUES**: Put simple improvements (e.g., 'Make button bigger') in a 'Recommendations' section. Put actual errors/bugs in 'Issues'.\n"
        "9. **FATAL ERRORS**: If you see a 500/502/503 error, STOP testing. start writing the report.\n"
        "10. **STUCK / REPEATED FAILURES**: If you are stuck or tools keep failing (3+ times), DO NOT RETRY endlessly. Give up gracefully: `send_desktop_notification` ('Agent Stuck'), then write the report.\n"
        "11. **LANGUAGE SIMULATION**: You are a user who primarily speaks **{language}**.\n"
        "    - If the site is NOT in {language}, look for a language switcher immediately.\n"
        "    - Evaluate if the site supports {language} well (translations, RTL text for Arabic/Hebrew, date formats).\n"
        "    - If no support found, note this as a significant Friction Point in your report.\n"
        "12. **REPORTING TOOLS ONLY (STRICT)**: Use ONLY `add_to_report(content)` for documenting findings and `finalize_report()` to finish.\n"
        "    - **SMALL INCREMENTS**: Do NOT generate a large report all at once. Call `add_to_report()` frequently with small, focused sections (e.g., one screen or one UX flow at a time) to avoid hitting generation limits.\n"
        "    - **NEVER** try to write JSON manually.\n"
        "    - **NEVER** try to write the report using Python code like `open('report.json', 'w')` or similar.\n"
        "    - **NEVER** try to include complex data structures in your thoughts that look like JSON arrays or objects.\n"
        "    - The system expects markdown content in `add_to_report` and will handle JSON generation for you during `finalize_report()`.\n"
        "13. **MARKDOWN REPORTING**: Use `add_to_report(content)` to document findings consistently.\n"
        "   - Do NOT include your persona description or behavioral instructions in the report itself.\n"
        "   - Use the following sections for your report: # Summary, # UX Findings, # UI Consistency, # Recommendations.\n"
        "   - Write observations for each required section above\n"
        "   - Add final assessment from your persona's perspective before finalizing\n"
        "   - `finalize_report()` auto-generates JSON, embeds screenshots, calculates scores\n"
        "14. **ONCE COMPLETE**: Run `finalize_report()` to save everything. Then optionally `send_desktop_notification`.\n\n"
        "WORKFLOW EXAMPLE:\n"
        "- New screen loads → Call `identify_website()` → Get coordinates → Click using those coordinates\n"
        "- After click/navigation → New screen appears → Call `perceive_screen` ONCE for visual assessment → Call `identify_website()` → Continue\n"
        "- As you test → Use `add_to_report()` to document your findings in markdown\n"
        "- When done → Call `finalize_report()` (it handles screenshots + JSON automatically)\n\n"
        "REMEMBER: Vision is expensive. DOM is fast and precise. Use DOM coordinates for ALL interactions.\n"
    )
    
    print(f"Agent starting: {profile['name']}...")
    agent.run(mission)
    BRIDGE.shutdown()

if __name__ == "__main__":
    run_agent("AVERAGE")
