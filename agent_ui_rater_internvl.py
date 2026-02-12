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
from transformers import AutoTokenizer, AutoModel 
from smolagents import CodeAgent, Tool, Model
from smolagents.models import ChatMessage, MessageRole
from playwright.sync_api import sync_playwright
from flask import Flask, request, jsonify

# --- Screenshot/Image Safety ---
from PIL import ImageFile
ImageFile.LOAD_TRUNCATED_IMAGES = True

# --- Configuration ---
OPENROUTER_API_KEY = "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"
REASONER_MODEL_ID = "stepfun/step-3.5-flash:free"
DEFAULT_TARGET_URL = "https://home.deriv.com/dashboard/signup-email?residence=aw&utm_source="

# --- Local Vision (InternVL2-1B) Initialization ---
print("Initializing Local Vision Model (InternVL2-1B)...")
device = "cuda:0" if torch.cuda.is_available() else "cpu"
torch_dtype = torch.bfloat16 if torch.cuda.is_available() else torch.float32

# InternVL2 helper functions
IMAGENET_MEAN = (0.485, 0.456, 0.406)
IMAGENET_STD = (0.229, 0.224, 0.225)

def build_transform(input_size):
    MEAN, STD = IMAGENET_MEAN, IMAGENET_STD
    transform = T.Compose([
        T.Lambda(lambda img: img.convert('RGB') if img.mode != 'RGB' else img),
        T.Resize((input_size, input_size), interpolation=InterpolationMode.BICUBIC),
        T.ToTensor(),
        T.Normalize(mean=MEAN, std=STD)
    ])
    return transform

def load_image_internvl(image, input_size=448):
    transform = build_transform(input_size=input_size)
    pixel_values = transform(image).unsqueeze(0)
    return pixel_values

try:
    vision_tokenizer = AutoTokenizer.from_pretrained("OpenGVLab/InternVL2-1B", trust_remote_code=True, use_fast=False)
    vision_model = AutoModel.from_pretrained(
        "OpenGVLab/InternVL2-1B",
        torch_dtype=torch_dtype,
        low_cpu_mem_usage=True,
        use_flash_attn=False,
        trust_remote_code=True
    ).eval().to(device)
    print(f"Local Vision Ready on {device}")
except Exception as e:
    print(f"Error loading Local Vision: {e}")
    vision_model = None
    vision_tokenizer = None

# --- User Profiles ---
USER_PROFILES = {
    "VERY_INEXPERIENCED": {
        "name": "Doris (Retired Librarian)",
        "tech_level": "Very Low",
        "description": (
            "You are Doris, a 72-year-old retired librarian. You are very cautious and easily overwhelmed by modern interfaces. "
            "You struggle to find buttons if they aren't clearly labeled with text. You avoid technical jargon and prefer "
            "step-by-step guidance. If something isn't obvious, you might get stuck or ask for help. "
            "Your report should focus heavily on clarity, font size, and whether the flow feels 'safe' and 'easy'."
        ),
        "behavior": "Extremely thorough but slow. Tends to over-analyze simple text. Gets confused by icons without labels."
    },
    "AVERAGE": {
        "name": "Mark (Retail Manager)",
        "tech_level": "Moderate",
        "description": (
            "You are Mark, a 35-year-old retail manager. You use your phone for banking, social media, and shopping. "
            "You are familiar with standard web patterns like hamburger menus and 'Next' buttons. "
            "You want things to 'just work' and don't have much patience for bugs, but you can usually figure things out. "
            "Your report should focus on efficiency and standard usability conventions."
        ),
        "behavior": "Practical and efficient. Follows common paths without much thought unless something breaks."
    },
    "TECH_SAVVY": {
        "name": "Alex (Software Engineer)",
        "tech_level": "High",
        "description": (
            "You are Alex, a 24-year-old software engineer. You are extremely tech-savvy and impatient with slow or poorly designed UIs. "
            "You notice subtle issues like inconsistent spacing, slow transitions, and lack of keyboard accessibility. "
            "You expect a high level of polish and advanced features. "
            "Your report should be very critical, focusing on technical debt, performance, and 'pro' features (or lack thereof)."
        ),
        "behavior": "Moves very fast. Looks for shortcuts. Expects high-quality animations and immediate feedback."
    }
}

# --- Playwright Bridge for Multi-threading Support ---
class PlaywrightBridge:
    def __init__(self, target_url, device_name="iPhone 12", browser_type="Chrome", resolution="390x844", extension_path="chromium/", record_video_dir="recordings/"):
        self.target_url = target_url
        self.device_name = device_name
        self.browser_type = browser_type.lower()
        self.resolution = resolution
        self.record_video_dir = record_video_dir
        
        # Resolve extension path relative to this script to handle execution from different directories
        if not os.path.isabs(extension_path):
            script_dir = os.path.dirname(os.path.abspath(__file__))
            self.extension_path = os.path.join(script_dir, extension_path)
        else:
            self.extension_path = extension_path
        self.cmd_queue = queue.Queue()
        self.initialized = threading.Event()
        self.thread = threading.Thread(target=self._run_loop, daemon=True)
        self.thread.start()

    def _run_loop(self):
        extension_path = os.path.abspath(self.extension_path)
        with sync_playwright() as p:
            # Browser Selection - Map common names to engines
            target_engine = self.browser_type.lower()
            if "firefox" in target_engine:
                browser_engine = p.firefox
            elif any(x in target_engine for x in ["safari", "webkit"]):
                browser_engine = p.webkit
            else:
                # Default to Chromium for Chrome, Edge, Brave, etc.
                browser_engine = p.chromium

            # Prepare browser-specific launch arguments
            launch_args = []
            if browser_engine == p.chromium:
                # Chromium-specific flags
                launch_args.extend([
                    "--no-sandbox", 
                    "--disable-setuid-sandbox",
                    f"--disable-extensions-except={extension_path}",
                    f"--load-extension={extension_path}",
                ])
            
            browser = browser_engine.launch(
                headless=False,
                args=launch_args
            )

            # Device Selection
            device_config = {}
            if self.device_name in p.devices:
                device_config = p.devices[self.device_name]
            elif self.device_name == "iOS":
                device_config = p.devices["iPhone 12"]
            elif self.device_name == "Android":
                device_config = p.devices["Pixel 5"]
            
            # Resolution override if provided (overrides device default viewport)
            if "x" in self.resolution:
                try:
                    w, h = map(int, self.resolution.split("x"))
                    device_config["viewport"] = {"width": w, "height": h}
                except:
                    pass

            context = browser.new_context(
                **device_config,
                record_video_dir=self.record_video_dir,
            )
            page = context.new_page()
            
            try:
                page.goto(self.target_url, timeout=45000)
                # 'load' is more reliable than 'networkidle' for sites with persistent tracking/analytics
                page.wait_for_load_state("load", timeout=20000)
            except Exception as e:
                print(f"Warning: Page load timed out or had issues: {e}. Proceeding anyway...")
            
            time.sleep(5) # Give it a few extra seconds for JS to settle
            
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
            browser.close()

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

# --- Report Template ---
REPORT_TEMPLATE_MD = """
# UI Assessment Report

## 1. Report Information
- **URL**: {url}
- **Test Date**: {date}
- **Environment**: Mobile (iPhone 12 Emulation)
- **Resolution**: {viewport}
- **Browser**: {browser_info}
- **Tester Profile**: {profile_name} ({profile_level})
- **Tester Persona**: {profile_desc}
- **Language**: English

## 2. Test Results Summary
- **Overall Score**: [Overall Score 0-100]
- **Grade**: [Grade A-F]
- **Passed Tests**: [Number of passed tests]
- **Failed Tests**: [Number of failed tests]
- **Warning Tests**: [Number of warning tests]
- **Total Tests**: [Total number of tests]

## 3. UX Flow & Usability
| Scenario | Expected Behavior | Actual Behavior | Status |
|----------|-------------------|-----------------|--------|
| Sign up flow | Registration | ... | Pass/Fail/Warning |
| [Custom Flow] | ... | ... | Pass/Fail |

## 4. Responsiveness
| Device | Scale (%) | Issues |
|--------|-----------|--------|
| Mobile (iPhone 12) | ... | ... |

## 5. UI Consistency Checklist
| Item | Status | Notes |
|------|--------|-------|
| Color usage matches design | Pass/Fail | |
| Typography consistent | Pass/Fail | |
| Spacing & alignment correct | Pass/Fail | |
| Icons & imagery consistent | Pass/Fail | |
| Branding applied correctly | Pass/Fail | |

## 6. Accessibility
- [ ] Color contrast acceptable (WCAG AA): Pass/Fail
- [ ] Text readable at 200% zoom: Pass/Fail
- [ ] Keyboard navigation works: Pass/Fail
- [ ] Focus states visible: Pass/Fail
- [ ] Screen reader labels present: Pass/Fail

## 7. Interaction & Feedback
| Element | Expected | Result |
|---------|----------|----------|
| Buttons | Hover/Active/Disabled | Pass/Fail |
| Forms | Validation & errors | Pass/Fail |
| Loaders | Clear indicators | Pass/Fail |
| Animations | Smooth & meaningful | Pass/Fail |

## 8. Issues & Defects
| ID | Type | Severity | Description | Steps |
|----|------|----------|-------------|-------|
| UX-01 | UX/UI/Accessibility | High/Medium/Low | ... | ... |

## 9. Overall Assessment
- **UI Quality**: [1-5] Stars
- **UX Quality**: [1-5] Stars
- **General Observations**: ...
- **Recommendations**: 1. ..., 2. ..., ...
"""


# --- OpenRouter Model Integration (For Reasoning) ---
class OpenRouterModel(Model):
    def __init__(self, api_key: str, model_id: str):
        self.api_key = api_key
        self.model_id = model_id
        self.url = "https://openrouter.ai/api/v1/chat/completions"
    
    def generate(self, messages, stop_sequences=None, grammar=None, **kwargs):
        formatted_messages = []
        for msg in messages:
            if isinstance(msg, ChatMessage):
                role = "user" if msg.role == MessageRole.USER else "assistant" if msg.role == MessageRole.ASSISTANT else "system"
                formatted_messages.append({"role": role, "content": msg.content})
            elif isinstance(msg, dict):
                formatted_messages.append(msg)
        
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        data = {"model": self.model_id, "messages": formatted_messages, "max_tokens": kwargs.get("max_new_tokens", 1024)}
        
        for attempt in range(10):
            try:
                response = requests.post(self.url, headers=headers, json=data, timeout=30)
                response.raise_for_status()
                result = response.json()
                content = result['choices'][0]['message']['content']
                return ChatMessage(role=MessageRole.ASSISTANT, content=content)
            except Exception as e:
                wait_time = (2 ** attempt) + random.uniform(0, 1)
                print(f"Retrying in {wait_time:.1f}s... (Attempt {attempt+1}/10)")
                time.sleep(wait_time)
        raise Exception("Failed to get response from OpenRouter.")

# --- Local Vision Request (InternVL2-1B) ---
def local_vision_request(prompt, image_bytes):
    if not vision_model or not vision_tokenizer:
        return "LOCAL VISION ERROR: Model not loaded."
    
    image = Image.open(BytesIO(image_bytes)).convert("RGB")
    
    # Load image using InternVL2 format
    pixel_values = load_image_internvl(image).to(torch_dtype).to(device)
    
    # Create question based on prompt
    question = f"<image>\nDescribe this mobile screen in detail, focusing on: {prompt}"
    generation_config = dict(max_new_tokens=512, do_sample=False)
    
    try:
        response = vision_model.chat(vision_tokenizer, pixel_values, question, generation_config)
        return f"Visual Analysis: {response}"
    except Exception as e:
        return f"LOCAL VISION ERROR: {str(e)}"

# Define project root directory (directory containing this script)
ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
RUNS_DIR = os.path.join(ROOT_DIR, "runs")
CURRENT_RUN_DIR = None # Will be set for each run

# --- Standard Tools ---

class ScreenPerceptionTool(Tool):
    name = "perceive_screen"
    description = "PURELY FOR UI RATING & DOCUMENTATION. Analyzes the visual layout via LOCAL InternVL2-1B Vision."
    inputs = {"focus_area": {"type": "string", "description": "Element/area to evaluate."}}
    output_type = "string"

    def forward(self, focus_area: str):
        def get_screen_data(p):
            return p.screenshot(), p.viewport_size, p.content(), p.title(), p.url
        screenshot_bytes, v_size, content, title, url = BRIDGE.run_command(get_screen_data)
        
        vw = v_size['width'] if v_size else 390
        vh = v_size['height'] if v_size else 844
        
        prompt = f"Analyze the current mobile screen focusing on: {focus_area}."
        description = local_vision_request(prompt, screenshot_bytes)

        # Save screenshot to current run's screenshots folder
        global CURRENT_RUN_DIR
        if CURRENT_RUN_DIR:
            screenshots_dir = os.path.join(CURRENT_RUN_DIR, "screenshots")
        else:
            # Fallback if not running in a specific run context
            screenshots_dir = os.path.join(ROOT_DIR, "screenshots")
            
        if not os.path.exists(screenshots_dir): os.makedirs(screenshots_dir)
        
        filename = f"screenshot_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
        file_path = os.path.join(screenshots_dir, filename)
        
        with open(file_path, "wb") as f: f.write(screenshot_bytes)
        
        # Track screenshot for embedding in markdown report
        global SCREENSHOT_LIST
        SCREENSHOT_LIST.append({"path": file_path, "focus": focus_area, "timestamp": datetime.now().strftime('%Y-%m-%d %H:%M:%S')})
        
        res = f"Viewport Size: {vw}x{vh}\n{description}\n\n[Screenshot saved as {os.path.relpath(file_path, ROOT_DIR)}]"
        return res

class ClickTool(Tool):
    name = "click_at_position"
    description = "Clicks at pixel coordinates."
    inputs = {
        "x": {"type": "integer", "description": "X coordinate in pixels"},
        "y": {"type": "integer", "description": "Y coordinate in pixels"}
    }
    output_type = "string"
    def forward(self, x, y):
        BRIDGE.run_command(lambda p, ax, ay: p.mouse.click(ax, ay), x, y)
        time.sleep(1)
        return f"Clicked at ({x}, {y})."

class TypeTool(Tool):
    name = "type_text"
    description = "Types text."
    inputs = {"text": {"type": "string", "description": "The text to type"}}
    output_type = "string"
    def forward(self, text):
        BRIDGE.run_command(lambda p, txt: p.keyboard.type(txt, delay=100), text)
        return f"Typed: {text}"

class PressKeyTool(Tool):
    name = "press_key"
    description = "Presses a key."
    inputs = {"key": {"type": "string", "description": "The key to press (e.g., 'Enter', 'Tab')"}}
    output_type = "string"
    def forward(self, key):
        BRIDGE.run_command(lambda p, k: p.keyboard.press(k), key)
        return f"Pressed: {key}"

class ScrollTool(Tool):
    name = "scroll"
    description = "Scrolls 'up' or 'down'."
    inputs = {"direction": {"type": "string", "description": "'up' or 'down'"}}
    output_type = "string"
    def forward(self, direction):
        delta = 800 if direction == "down" else -800
        BRIDGE.run_command(lambda p, d: p.mouse.wheel(0, d), delta)
        time.sleep(1)
        return f"Scrolled {direction}."

class IdentifyWebsiteTool(Tool):
    name = "identify_website"
    description = "Extracts coordinates from live DOM."
    inputs = {}
    output_type = "string"
    def forward(self):
        def extract_info(page):
            btns = page.query_selector_all('button, a, [role="button"]')
            res = "Buttons Found:\n"
            for b in btns[:20]:
                txt = (b.inner_text() or "Button").strip()
                box = b.bounding_box()
                if box: res += f"- {txt}: ({int(box['x']+box['width']/2)}, {int(box['y']+box['height']/2)})\n"
            fields = page.query_selector_all('input, textarea')
            res += "\nFields Found:\n"
            for f in fields[:20]:
                name = f.get_attribute('name') or f.get_attribute('id') or f.get_attribute('placeholder') or "Field"
                box = f.bounding_box()
                if box: res += f"- {name}: ({int(box['x']+box['width']/2)}, {int(box['y']+box['height']/2)})\n"
            return res
        return BRIDGE.run_command(extract_info)

# --- Global Session State for Temp Mail ---
TEMP_MAIL_SESSION = {
    "email": None,
    "password": None,
    "token": None
}

class TempMailTool(Tool):
    name = "temp_mail"
    description = "Handles temporary email generation and inbox checking for verification codes."
    inputs = {
        "action": {"type": "string", "description": "'generate' to get a new email, or 'check' to read messages."},
        "email": {"type": "string", "description": "The email address to check (required for 'check' action).", "nullable": True}
    }
    output_type = "string"

    def forward(self, action: str, email: str = None):
        global TEMP_MAIL_SESSION
        
        def login(addr, pwd):
            resp = requests.post("https://api.mail.tm/token", json={
                "address": addr,
                "password": pwd
            }, timeout=10)
            resp.raise_for_status()
            token = resp.json()['token']
            TEMP_MAIL_SESSION["token"] = token
            return token

        try:
            if action == "generate":
                domains_resp = requests.get("https://api.mail.tm/domains", timeout=10)
                domains_resp.raise_for_status()
                domain = domains_resp.json()['hydra:member'][0]['domain']
                
                username = "".join(random.choices(string.ascii_lowercase + string.digits, k=10))
                password = "".join(random.choices(string.ascii_letters + string.digits, k=12))
                address = f"{username}@{domain}"
                
                create_resp = requests.post("https://api.mail.tm/accounts", json={
                    "address": address,
                    "password": password
                }, timeout=10)
                create_resp.raise_for_status()
                
                TEMP_MAIL_SESSION["email"] = address
                TEMP_MAIL_SESSION["password"] = password
                login(address, password)
                
                return address

            elif action == "check":
                if email and TEMP_MAIL_SESSION["email"] != email:
                    return f"Error: Email mismatch."

                if not TEMP_MAIL_SESSION["token"]:
                    return "Error: No session."
                
                headers = {"Authorization": f"Bearer {TEMP_MAIL_SESSION['token']}"}
                msg_list_resp = requests.get("https://api.mail.tm/messages", headers=headers, timeout=10)
                msg_list_resp.raise_for_status()

                messages = msg_list_resp.json()['hydra:member']
                if not messages: return "Inbox is empty."
                
                msg_id = messages[0]['id']
                msg_detail_resp = requests.get(f"https://api.mail.tm/messages/{msg_id}", headers=headers, timeout=10)
                msg_detail_resp.raise_for_status()
                msg_data = msg_detail_resp.json()
                
                return f"From: {msg_data['from']['address']}\nSubject: {msg_data['subject']}\nContent: {msg_data['text']}"
            
            return "Invalid action."
        except Exception as e:
            return f"Mail.tm Error: {str(e)}"

class WhatsAppTool(Tool):
    name = "send_whatsapp"
    description = "Sends status updates."
    inputs = {"message": {"type": "string", "description": "The message text to send via WhatsApp"}}
    output_type = "string"
    def forward(self, message):
        try:
            requests.get(
                f"https://api.callmebot.com/whatsapp.php?phone=60182360513&text={message.replace(' ', '+')}&apikey=2174324",
                timeout=5  # 5 second timeout to prevent hanging
            )
            return "WhatsApp sent."
        except Exception as e:
            print(f"WhatsApp notification failed: {e}")
            return "WhatsApp notification failed (non-critical)."

class AddToReportTool(Tool):
    name = "add_to_report"
    description = "Buffers report sections."
    inputs = {"content": {"type": "string", "description": "Markdown content to add to the report"}}
    output_type = "string"
    def forward(self, content):
        global REPORT_BUFFER
        REPORT_BUFFER.append(content)
        return "Added to report."

class UpdateJsonReportTool(Tool):
    name = "update_json_report"
    description = "Incrementally updates the results.json file with partial data. Use this as you finish sections (ux_flows, ui_consistency, etc.)."
    inputs = {
        "partial_json": {"type": "string", "description": "A JSON string containing the block of data to merge (e.g., {'ux_flows': [...]})."}
    }
    output_type = "string"
    def forward(self, partial_json: str):
        try:
            print(f"UpdateJsonReportTool: Received partial JSON: {partial_json[:200]}...")
            new_data = json.loads(partial_json)
            data = {}
            
            global CURRENT_RUN_DIR
            if CURRENT_RUN_DIR:
                results_file = os.path.join(CURRENT_RUN_DIR, "results.json")
            else:
                results_file = os.path.join(ROOT_DIR, "results.json")
            
            if os.path.exists(results_file):
                with open(results_file, "r") as f:
                    data = json.load(f)
            
            # Recursive merge for dictionaries, simple update for others
            def deep_merge(target, source):
                for key, value in source.items():
                    if isinstance(value, dict) and key in target and isinstance(target[key], dict):
                        deep_merge(target[key], value)
                    else:
                        target[key] = value
                return target
            
            data = deep_merge(data, new_data)
            
            with open(results_file, "w") as f:
                json.dump(data, f, indent=4)
                
            # Keep root results.json updated as "latest"
            try:
                root_results = os.path.join(ROOT_DIR, "results.json")
                with open(root_results, "w") as f:
                    json.dump(data, f, indent=4)
            except: pass
            
            print("UpdateJsonReportTool: results.json updated successfully.")
            return "JSON report incrementally updated."
        except Exception as e:
            print(f"UpdateJsonReportTool error: {e}")
            return f"Error updating JSON: {e}"

class FinalizeReportTool(Tool):
    name = "finalize_report"
    description = "Saves reports (Markdown and JSON)."
    inputs = {}
    output_type = "string"
    def forward(self):
        global REPORT_BUFFER, SCREENSHOT_LIST, REPORT_TIMESTAMP, CURRENT_RUN_DIR
        
        # Use existing run directory or create one
        if CURRENT_RUN_DIR:
            report_subdir = CURRENT_RUN_DIR
        else:
            # Fallback
            reports_dir = os.path.join(ROOT_DIR, "reports")
            timestamp = REPORT_TIMESTAMP or datetime.now().strftime("%Y%m%d_%H%M%S")
            report_subdir = os.path.join(reports_dir, timestamp)
            if not os.path.exists(report_subdir): os.makedirs(report_subdir)
        
        # Move screenshots to report folder (if they aren't already there)
        screenshots_dir = os.path.join(report_subdir, "screenshots")
        if SCREENSHOT_LIST and not os.path.exists(screenshots_dir):
            os.makedirs(screenshots_dir)
        
        # Copy and update screenshot paths
        updated_screenshots = []
        for shot in SCREENSHOT_LIST:
            if os.path.exists(shot['path']):
                filename = os.path.basename(shot['path'])
                new_path = os.path.join(screenshots_dir, filename)
                
                # Only copy if source and dest are different files
                if os.path.abspath(shot['path']) != os.path.abspath(new_path):
                    import shutil
                    try:
                        shutil.copy2(shot['path'], new_path)
                    except shutil.SameFileError:
                        pass
                        
                # Use relative path for markdown/PDF to ensure portability
                # strict relative path from report.md (which is in report_subdir)
                shot['path'] = f"screenshots/{filename}" 
                updated_screenshots.append(shot)
        
        # Add screenshots section to markdown
        if updated_screenshots:
            screenshots_md = "\n\n## Screenshots\n\n"
            for i, shot in enumerate(updated_screenshots, 1):
                screenshots_md += f"### Screenshot {i}: {shot['focus']}\n"
                screenshots_md += f"*Captured at: {shot['timestamp']}*\n\n"
                screenshots_md += f"![{shot['focus']}]({shot['path']})\n\n"
            REPORT_BUFFER.append(screenshots_md)
        
        # Save MD with embedded screenshots
        md_content = "\n\n".join(REPORT_BUFFER)
        md_path = os.path.join(report_subdir, "report.md")
        with open(md_path, "w") as f: f.write(md_content)
        
        # Generate PDF from markdown
        try:
            import markdown2
            from weasyprint import HTML, CSS
            
            # Convert markdown to HTML
            html_content = markdown2.markdown(md_content, extras=["tables", "fenced-code-blocks", "code-friendly"])
            
            # Create styled HTML document
            styled_html = f"""
<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; 
               max-width: 900px; margin: 40px auto; padding: 20px; line-height: 1.6; }}
        h1 {{ color: #2c3e50; border-bottom: 3px solid #3498db; padding-bottom: 10px; page-break-after: avoid; }}
        h2 {{ color: #34495e; margin-top: 30px; page-break-after: avoid; }}
        h3 {{ color: #7f8c8d; page-break-after: avoid; }}
        code {{ background: #f4f4f4; padding: 2px 6px; border-radius: 3px; font-size: 0.9em; }}
        pre {{ background: #f4f4f4; padding: 15px; border-radius: 5px; overflow-x: auto; }}
        img {{ max-width: 75%; height: auto; display: block; margin: 20px auto; border: 1px solid #ddd; box-shadow: 0 4px 8px rgba(0,0,0,0.1); border-radius: 4px; }}
        table {{ border-collapse: collapse; width: 100%; margin: 20px 0; page-break-inside: avoid; }}
        th, td {{ border: 1px solid #ddd; padding: 12px; text-align: left; }}
        th {{ background-color: #3498db; color: white; }}
        tr:nth-child(even) {{ background-color: #f2f2f2; }}
        strong {{ color: #2c3e50; }}
        ul, ol {{ margin: 10px 0; padding-left: 30px; }}
        @page {{ margin: 2cm; }}
    </style>
</head>
<body>
    {html_content}
</body>
</html>
"""
            
            # Generate PDF
            pdf_path = os.path.join(report_subdir, "report.pdf")
            HTML(string=styled_html, base_url=report_subdir).write_pdf(pdf_path)
            print(f"✅ PDF report generated: {pdf_path}")
            
        except ImportError as e:
            print(f"⚠️  PDF generation skipped (missing library): {e}")
            print("   Install with: pip install weasyprint")
        except Exception as e:
            print(f"⚠️  PDF generation failed: {e}")
        
        # Auto-generate JSON from markdown content
        # Parse the markdown to extract structured data
        try:
            # Simple heuristic-based JSON generation
            json_data = {}
            
            # Count issues mentioned in report
            issues_count = md_content.lower().count('issue') + md_content.lower().count('problem') + md_content.lower().count('bug')
            recommendations_count = md_content.lower().count('recommend') + md_content.lower().count('should')
            
            # Estimate score based on content sentiment
            positive_words = ['good', 'great', 'excellent', 'clear', 'easy', 'intuitive', 'smooth', 'works', 'functional']
            negative_words = ['bad', 'poor', 'confusing', 'difficult', 'broken', 'missing', 'inconsistent', 'fails', 'error']
            
            positive_count = sum(md_content.lower().count(word) for word in positive_words)
            negative_count = sum(md_content.lower().count(word) for word in negative_words)
            
            # Calculate score (0-100)
            if positive_count + negative_count > 0:
                score = int((positive_count / (positive_count + negative_count)) * 100)
            else:
                score = 50
            
            # Determine grade
            if score >= 90: grade = 'A'
            elif score >= 80: grade = 'B'
            elif score >= 70: grade = 'C'
            elif score >= 60: grade = 'D'
            else: grade = 'F'
            
            json_data['summary'] = {
                'overall_score': score,
                'total_tests': max(issues_count + recommendations_count, 1),
                'passed_tests': positive_count,
                'failed_tests': negative_count,
                'warning_tests': recommendations_count,
                'grade': grade
            }
            
            # Extract UX flows from markdown (look for flow-related sections)
            ux_flows = []
            if 'sign-up' in md_content.lower() or 'signup' in md_content.lower():
                ux_flows.append({
                    'scenario': 'Email Sign-up Flow',
                    'expected': 'User can complete registration via email',
                    'actual': 'Flow completed' if 'complet' in md_content.lower() else 'Issues found',
                    'status': 'Pass' if score > 60 else 'Fail'
                })
            json_data['ux_flows'] = ux_flows
            
            # Extract UI consistency items
            ui_consistency = []
            consistency_items = ['color', 'typography', 'spacing', 'alignment', 'icons', 'branding']
            for item in consistency_items:
                if item in md_content.lower():
                    status = 'Pass' if any(pos in md_content.lower() for pos in ['consistent', 'good', 'clear']) else 'Fail'
                    ui_consistency.append({
                        'item': item.capitalize(),
                        'status': status,
                        'notes': f'Mentioned in report'
                    })
            json_data['ui_consistency'] = ui_consistency
            
            # Extract accessibility items
            accessibility = []
            accessibility_checks = [
                ('color contrast', 'WCAG AA'),
                ('text readable', '200% zoom'),
                ('keyboard navigation', 'Tab support'),
                ('focus states', 'Visible focus'),
                ('screen reader', 'ARIA labels')
            ]
            for check, desc in accessibility_checks:
                if check.replace(' ', '') in md_content.lower().replace(' ', ''):
                    result = 'Pass' if 'good' in md_content.lower() or 'clear' in md_content.lower() else 'Fail'
                    accessibility.append({
                        'check': desc,
                        'result': result
                    })
            json_data['accessibility'] = accessibility
            
            # Extract interaction items
            interactions = []
            interaction_elements = ['button', 'form', 'loader', 'animation']
            for element in interaction_elements:
                if element in md_content.lower():
                    interactions.append({
                        'element': element.capitalize() + 's',
                        'expected': 'Interactive feedback',
                        'result': 'Pass' if score > 60 else 'Needs improvement'
                    })
            json_data['interactions'] = interactions
            
            # Extract responsiveness data
            responsiveness = []
            if 'mobile' in md_content.lower() or 'responsive' in md_content.lower():
                responsiveness.append({
                    'device': 'Mobile',
                    'scale': '100%',
                    'issues': 'None' if score > 70 else 'Some issues found'
                })
            json_data['responsiveness'] = responsiveness
            
            # Extract issues from markdown
            issues = []
            # Look for numbered issues or bullet points with negative keywords
            lines = md_content.split('\n')
            issue_id = 1
            for line in lines:
                line_lower = line.lower()
                # Skip headers, table rows, and short lines
                if line.strip().startswith('#') or line.strip().startswith('|') or len(line.strip()) < 10:
                    continue
                    
                if any(word in line_lower for word in ['issue', 'problem', 'bug', 'error', 'missing', 'broken']):
                    # Determine severity based on keywords
                    if any(word in line_lower for word in ['critical', 'broken', 'error']):
                        severity = 'High'
                    elif any(word in line_lower for word in ['missing', 'inconsistent']):
                        severity = 'Medium'
                    else:
                        severity = 'Low'
                    
                    issues.append({
                        'id': f'UX-{issue_id:02d}',
                        'type': 'UX/UI',
                        'severity': severity,
                        'description': line.strip()[:100],  # First 100 chars
                        'steps': 'See markdown report'
                    })
                    issue_id += 1
                    if issue_id > 10:  # Limit to 10 issues
                        break
            json_data['issues'] = issues
            
            # Generate persona-specific model thoughts
            global CURRENT_PROFILE
            if CURRENT_PROFILE:
                persona_name = CURRENT_PROFILE.get('name', 'Unknown')
                tech_level = CURRENT_PROFILE.get('tech_level', 'Unknown')
                
                # Create persona-specific feedback
                if tech_level == 'Very Low':
                    persona_thoughts = f"From {persona_name}'s perspective (low-tech user): "
                    if score > 70:
                        persona_thoughts += "The interface is clear and easy to follow. Text labels are helpful and the flow feels safe."
                    else:
                        persona_thoughts += "Some areas are confusing or overwhelming. More guidance and clearer labels would help."
                elif tech_level == 'High':
                    persona_thoughts = f"From {persona_name}'s perspective (tech-savvy user): "
                    if score > 70:
                        persona_thoughts += "The interface is functional but lacks polish. Missing advanced features and optimizations."
                    else:
                        persona_thoughts += "Significant UX debt detected. Poor performance, missing pro features, and inconsistent design patterns."
                else:  # Moderate
                    persona_thoughts = f"From {persona_name}'s perspective (average user): "
                    if score > 70:
                        persona_thoughts += "The interface works well and follows familiar patterns. Generally efficient and intuitive."
                    else:
                        persona_thoughts += "Some usability issues that could frustrate users. The flow could be smoother."
                
                persona_thoughts += f" Found {len(issues)} issues, tested {len(ux_flows)} flows, {recommendations_count} recommendations."
            else:
                persona_thoughts = f"Auto-generated from markdown report. Found {len(issues)} issues, {len(ux_flows)} flows tested, {recommendations_count} recommendations."
            
            json_data['overall_assessment'] = {
                'ui_quality': min(5, max(1, int(score / 20))),
                'ux_quality': min(5, max(1, int(score / 20))),
                'model_thoughts': persona_thoughts
            }
            
            # Save JSON to report folder
            json_path = os.path.join(report_subdir, "results.json")
            
            # Load base skeleton if exists
            base_data = {}
            results_file = os.path.join(ROOT_DIR, "results.json")
            if os.path.exists(results_file):
                with open(results_file, "r") as f:
                    base_data = json.load(f)
            
            # Merge with generated data
            base_data.update(json_data)
            
            # Save to timestamped location
            with open(json_path, "w") as f:
                json.dump(base_data, f, indent=4)
            
            # Also update the main results.json in project root
            with open(results_file, "w") as f:
                json.dump(base_data, f, indent=4)
                
        except Exception as e:
            print(f"Warning: Could not auto-generate JSON: {e}")
        
        print(f"✅ Report saved to: {report_subdir}/")
        return f"Report saved to {report_subdir}/"

REPORT_BUFFER = []
SCREENSHOT_LIST = []  # Track screenshots for embedding in report
CURRENT_PROFILE = None  # Track current user profile for persona-aware reporting
REPORT_TIMESTAMP = None  # Track report timestamp for consistent naming
tools = [ScreenPerceptionTool(), ClickTool(), TypeTool(), PressKeyTool(), ScrollTool(), IdentifyWebsiteTool(), TempMailTool(), AddToReportTool(), FinalizeReportTool(), UpdateJsonReportTool(), WhatsAppTool()]

def signal_handler(sig, frame):
    print("\nInterrupt received. Closing safely...")
    if BRIDGE:
        BRIDGE.shutdown()
    sys.exit(0)

signal.signal(signal.SIGINT, signal_handler)
signal.signal(signal.SIGTERM, signal_handler)

def run_agent(profile_key="AVERAGE", target_url=None):
    global CURRENT_PROFILE, REPORT_TIMESTAMP, CURRENT_RUN_DIR
    
    # Set timestamp if not already set
    if not REPORT_TIMESTAMP:
        REPORT_TIMESTAMP = datetime.now().strftime("%Y%m%d_%H%M%S")
    
    # Setup run directory if not already set
    if not CURRENT_RUN_DIR:
        CURRENT_RUN_DIR = os.path.join(RUNS_DIR, REPORT_TIMESTAMP)
        if not os.path.exists(CURRENT_RUN_DIR):
            os.makedirs(CURRENT_RUN_DIR)
            
    # Ensure screenshots dir exists
    screenshots_dir = os.path.join(CURRENT_RUN_DIR, "screenshots")
    if not os.path.exists(screenshots_dir):
        os.makedirs(screenshots_dir)
        
    if BRIDGE:
        BRIDGE.target_url = target_url or DEFAULT_TARGET_URL
        BRIDGE.initialized.wait()
        
    profile = USER_PROFILES.get(profile_key, USER_PROFILES["AVERAGE"])
    CURRENT_PROFILE = profile  # Set global profile for persona-aware reporting
    profile_info = f"PERSONA: {profile['name']}\nTECH LEVEL: {profile['tech_level']}\nDESCRIPTION: {profile['description']}\nBEHAVIOR: {profile['behavior']}"
    brain = OpenRouterModel(OPENROUTER_API_KEY, REASONER_MODEL_ID)
    agent = CodeAgent(tools=tools, model=brain, max_steps=150, verbosity_level=2)
    
    current_url = target_url or DEFAULT_TARGET_URL
    user_request = (
        f"YOU ARE TESTING AS THE FOLLOWING USER PROFILE:\n{profile_info}\n\n"
        "You are a MOBILE SIGN-UP TESTING AGENT using a DOM-FIRST strategy with LOCAL VISION backup.\n"
        f"TARGET URL: {current_url}\n\n"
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
        "9. **MARKDOWN REPORTING**: Use `add_to_report(content)` to document findings.\n"
        "   - Write observations for each required section above\n"
        "   - Add final assessment from your persona's perspective before finalizing\n"
        "   - `finalize_report()` auto-generates JSON, embeds screenshots, calculates scores\n"
        "10. **ONCE COMPLETE**: Run `finalize_report()` to save everything.\n\n"
        "WORKFLOW EXAMPLE:\n"
        "- New screen loads → Call `identify_website()` → Get coordinates → Click using those coordinates\n"
        "- After click/navigation → New screen appears → Call `perceive_screen` ONCE for visual assessment → Call `identify_website()` → Continue\n"
        "- As you test → Use `add_to_report()` to document your findings in markdown\n"
        "- When done → Call `finalize_report()` (it handles screenshots + JSON automatically)\n\n"
        "REMEMBER: Vision is expensive. DOM is fast and precise. Use DOM coordinates for ALL interactions.\n"
    )
    
    # Create skeleton for this run in current run dir to indicate start
    skeleton = {
        "report_info": {
            "url": target_url or DEFAULT_TARGET_URL,
            "test_date": datetime.now().strftime("%Y-%m-%d"),
            "tester_profile": profile['name'],
            "status": "Running"
        },
        "summary": {"overall_score": 0, "grade": "Running..."}
    }
    
    results_file = os.path.join(CURRENT_RUN_DIR, "results.json")
    try:
        with open(results_file, "w") as f:
            json.dump(skeleton, f, indent=4)
        
        # Also update root results.json for simple frontend access (legacy support)
        root_results = os.path.join(ROOT_DIR, "results.json")
        with open(root_results, "w") as f:
            json.dump(skeleton, f, indent=4)
            
    except Exception as e:
        print(f"Warning: Could not save initial results.json: {e}")

    print(f"Agent starting task with profile: {profile['name']}...")
    try:
        result = agent.run(user_request)
        print(f"run_agent: mission completed. Result: {result}")
    except KeyboardInterrupt:
        print("Agent interrupted by user.")
        raise
    except Exception as e:
        print(f"Agent Error during mission: {type(e).__name__}: {e}")
        import traceback
        traceback.print_exc()
    finally:
        if BRIDGE:
            BRIDGE.shutdown()

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", choices=list(USER_PROFILES.keys()), default="AVERAGE")
    parser.add_argument("--url", help="Target URL for testing", default=DEFAULT_TARGET_URL)
    parser.add_argument("--http", action="store_true", help="Start as HTTP microservice")
    args = parser.parse_args()
    
    if args.http:
        app = Flask(__name__)
        agent_lock = threading.Lock()
        
        @app.route('/test', methods=['POST'])
        def test():
            with agent_lock:
                data = request.json
                url = data.get('url', DEFAULT_TARGET_URL)
                profile = data.get('profile', 'AVERAGE')
                device = data.get('device', 'iPhone 12')
                browser_name = data.get('browser', 'Chrome')
                resolution = data.get('resolution', '390x844')
                
                print(f"HTTP request received: URL={url}, Profile={profile}, Local Vision=InternVL2-1B")
                
                global REPORT_BUFFER, SCREENSHOT_LIST, BRIDGE, REPORT_TIMESTAMP
                REPORT_BUFFER = []
                SCREENSHOT_LIST = []  # Reset screenshot list for new test
                REPORT_TIMESTAMP = datetime.now().strftime("%Y%m%d_%H%M%S")  # Set timestamp for this run
                
                skeleton = {
                    "report_info": {
                        "url": url,
                        "test_date": datetime.now().strftime("%Y-%m-%d"),
                        "environment": device,
                        "browser": browser_name,
                        "resolution": resolution,
                        "tester_profile": USER_PROFILES.get(profile, {}).get('name', profile),
                        "language": "English (Local Vision)"
                    },
                    "summary": {"overall_score": 0, "total_tests": 0, "passed_tests": 0, "failed_tests": 0, "warning_tests": 0, "grade": "F"},
                    "ux_flows": [], "ui_consistency": [], "accessibility": [], "interactions": [], "responsiveness": [], "issues": [],
                    "overall_assessment": {"ui_quality": 0, "ux_quality": 0, "model_thoughts": ""}
                }
                with open("results.json", "w") as f: json.dump(skeleton, f, indent=4)
            
            BRIDGE = PlaywrightBridge(target_url=url, device_name=device, browser_type=browser_name, resolution=resolution)
            try:
                run_agent(profile, target_url=url)
                if os.path.exists("results.json"):
                    with open("results.json", "r") as f: results = json.load(f)
                    return jsonify(results)
                return jsonify({"error": "Results not generated"}), 500
            except Exception as e: return jsonify({"error": str(e)}), 500
            finally:
                if BRIDGE: BRIDGE.shutdown()
        
        @app.route('/report', methods=['GET'])
        def get_report():
            """Serve the markdown report as HTML"""
            if not os.path.exists("openrouter_assessment_report.md"):
                return jsonify({"error": "Report not found"}), 404
            
            try:
                import markdown2
                with open("openrouter_assessment_report.md", "r") as f:
                    md_content = f.read()
                
                # Convert markdown to HTML with extras
                html_content = markdown2.markdown(md_content, extras=["tables", "fenced-code-blocks", "code-friendly"])
                
                # Wrap in a nice HTML template
                html_page = f"""
<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>UI Assessment Report</title>
    <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; 
               max-width: 900px; margin: 40px auto; padding: 20px; line-height: 1.6; }}
        h1 {{ color: #2c3e50; border-bottom: 3px solid #3498db; padding-bottom: 10px; }}
        h2 {{ color: #34495e; margin-top: 30px; }}
        h3 {{ color: #7f8c8d; }}
        code {{ background: #f4f4f4; padding: 2px 6px; border-radius: 3px; font-size: 0.9em; }}
        pre {{ background: #f4f4f4; padding: 15px; border-radius: 5px; overflow-x: auto; }}
        img {{ max-width: 100%; height: auto; border: 1px solid #ddd; border-radius: 4px; margin: 10px 0; }}
        table {{ border-collapse: collapse; width: 100%; margin: 20px 0; }}
        th, td {{ border: 1px solid #ddd; padding: 12px; text-align: left; }}
        th {{ background-color: #3498db; color: white; }}
        tr:nth-child(even) {{ background-color: #f2f2f2; }}
        strong {{ color: #2c3e50; }}
        ul, ol {{ margin: 10px 0; padding-left: 30px; }}
    </style>
</head>
<body>
    {html_content}
</body>
</html>
"""
                return html_page
            except ImportError:
                # Fallback: serve raw markdown
                with open("openrouter_assessment_report.md", "r") as f:
                    return f"<pre>{f.read()}</pre>"
            except Exception as e:
                return jsonify({"error": str(e)}), 500

        print("Starting Local Vision Agent HTTP microservice on port 5001...")
        app.run(host='0.0.0.0', port=5001)
    else:
        BRIDGE = PlaywrightBridge(target_url=args.url)
        try: run_agent(args.profile, target_url=args.url)
        except KeyboardInterrupt:
            if BRIDGE: BRIDGE.shutdown()
