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
from PIL import ImageFile
from plyer import notification
import cv2
import numpy as np



ImageFile.LOAD_TRUNCATED_IMAGES = True

OPENROUTER_API_KEY = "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"
REASONER_MODEL_ID = "stepfun/step-3.5-flash:free"
DEFAULT_TARGET_URL = "https://home.deriv.com/dashboard/signup-email?residence=aw&utm_source="

print("Initializing Local Vision Model (InternVL2-1B)...")
device = "cuda:0" if torch.cuda.is_available() else "cpu"
torch_dtype = torch.bfloat16 if torch.cuda.is_available() else torch.float32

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

class PlaywrightBridge:
    def __init__(self, target_url, device_name="iPhone 12", browser_type="Chrome", resolution="390x844", extension_path="chromium/", record_video_dir="recordings/"):
        self.target_url = target_url
        self.device_name = device_name
        self.browser_type = browser_type.lower()
        self.resolution = resolution
        self.record_video_dir = record_video_dir
        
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
            target_engine = self.browser_type.lower()
            if "firefox" in target_engine:
                browser_engine = p.firefox
            elif any(x in target_engine for x in ["safari", "webkit"]):
                browser_engine = p.webkit
            else:
                browser_engine = p.chromium

            launch_args = []
            if browser_engine == p.chromium:
                launch_args.extend([
                    "--no-sandbox", 
                    "--disable-setuid-sandbox",
                    f"--disable-extensions-except={extension_path}",
                    f"--load-extension={extension_path}",
                    "--disable-dev-shm-usage",
                ])
            
            device_config = {}
            if self.device_name in p.devices:
                device_config = p.devices[self.device_name].copy()
            elif self.device_name == "iOS":
                device_config = p.devices["iPhone 12"].copy()
            elif self.device_name == "Android":
                device_config = p.devices["Pixel 5"].copy()
            
            if "x" in self.resolution:
                try:
                    w, h = map(int, self.resolution.split("x"))
                    device_config["viewport"] = {"width": w, "height": h}
                except:
                    pass

            # Filter out keys not supported by launch_persistent_context
            device_config.pop("default_browser_type", None)

            user_data_dir = os.path.join(CURRENT_RUN_DIR, "user_data")
            if not os.path.exists(user_data_dir):
                os.makedirs(user_data_dir)

            context = browser_engine.launch_persistent_context(
                user_data_dir,
                headless=False,
                args=launch_args,
                record_video_dir=self.record_video_dir,
                **device_config
            )
            page = context.pages[0] if context.pages else context.new_page()
            
            # Click visualization script
            click_vis_js = """
            window.addEventListener('mousedown', (e) => {
                const dot = document.createElement('div');
                dot.className = 'playwright-click-dot';
                dot.style.position = 'fixed';
                dot.style.left = (e.clientX - 15) + 'px';
                dot.style.top = (e.clientY - 15) + 'px';
                dot.style.width = '30px';
                dot.style.height = '30px';
                dot.style.borderRadius = '50%';
                dot.style.background = 'rgba(255, 0, 0, 0.8)';
                dot.style.border = '2px solid white';
                dot.style.zIndex = '999999999';
                dot.style.pointerEvents = 'none';
                dot.style.transition = 'transform 0.4s ease-out, opacity 0.4s ease-out';
                dot.style.transform = 'scale(0.2)';
                document.body.appendChild(dot);
                setTimeout(() => {
                    dot.style.transform = 'scale(1.2)';
                    dot.style.opacity = '0';
                }, 10);
                setTimeout(() => dot.remove(), 500);
            }, true);
            window.addEventListener('touchstart', (e) => {
                const touch = e.touches[0];
                const dot = document.createElement('div');
                dot.className = 'playwright-touch-dot';
                dot.style.position = 'fixed';
                dot.style.left = (touch.clientX - 15) + 'px';
                dot.style.top = (touch.clientY - 15) + 'px';
                dot.style.width = '30px';
                dot.style.height = '30px';
                dot.style.borderRadius = '50%';
                dot.style.background = 'rgba(0, 120, 255, 0.8)';
                dot.style.border = '2px solid white';
                dot.style.zIndex = '999999999';
                dot.style.pointerEvents = 'none';
                dot.style.transition = 'transform 0.4s ease-out, opacity 0.4s ease-out';
                dot.style.transform = 'scale(0.2)';
                document.body.appendChild(dot);
                setTimeout(() => {
                    dot.style.transform = 'scale(1.2)';
                    dot.style.opacity = '0';
                }, 10);
                setTimeout(() => dot.remove(), 500);
            }, true);
            """
            try:
                page.add_init_script(click_vis_js)
                page.goto(self.target_url, timeout=45000)
                page.wait_for_load_state("load", timeout=20000)
            except Exception as e:
                print(f"Warning: Page load timed out or had issues: {e}. Proceeding anyway...")
            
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

REPORT_TEMPLATE_MD = """
# UI Assessment Report

## 1. Report Information
- **URL**: {url}
- **Test Date**: {date}
- **Environment**: {device_name}
- **Resolution**: {viewport}
- **Browser**: {browser_info}
- **Tester Profile**: {profile_name} ({profile_level})
- **Tester Persona**: {profile_desc}
- **Testing Objective**: {mission_goal}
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
        # Slightly reduced max_tokens (1536) to prevent API rejections on some free tier models
        data = {
            "model": self.model_id, 
            "messages": formatted_messages, 
            "max_tokens": kwargs.get("max_new_tokens", 4096),
            "reasoning": {"enabled": True}
        }
        
        for attempt in range(10):
            try:
                # Increased timeout to 120s for reasoning models
                response = requests.post(self.url, headers=headers, json=data, timeout=120)
                response.raise_for_status()
                result = response.json()
                content = result['choices'][0]['message']['content']
                return ChatMessage(role=MessageRole.ASSISTANT, content=content)
            except Exception as e:
                error_msg = str(e)
                try:
                    if 'response' in locals() and response is not None:
                        error_msg = f"{e} - Raw Response: {response.text}"
                except: pass
                
                wait_time = (2 ** attempt) + random.uniform(0, 1)
                print(f"OpenRouter Error: {error_msg}")
                print(f"Retrying in {wait_time:.1f}s... (Attempt {attempt+1}/10)")
                time.sleep(wait_time)
        raise Exception("Failed to get response from OpenRouter.")

def local_vision_request(prompt, image_bytes):
    if not vision_model or not vision_tokenizer:
        return "LOCAL VISION ERROR: Model not loaded."
    
    image = Image.open(BytesIO(image_bytes)).convert("RGB")
    
    pixel_values = load_image_internvl(image).to(torch_dtype).to(device)
    
    question = f"<image>\nDescribe this mobile screen in detail, focusing on: {prompt}"
    generation_config = dict(max_new_tokens=512, do_sample=False)
    
    try:
        response = vision_model.chat(vision_tokenizer, pixel_values, question, generation_config)
        return f"Visual Analysis: {response}"
    except Exception as e:
        return f"LOCAL VISION ERROR: {str(e)}"

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
RUNS_DIR = os.path.join(ROOT_DIR, "runs")
CURRENT_RUN_DIR = None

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

        global CURRENT_RUN_DIR
        if CURRENT_RUN_DIR:
            screenshots_dir = os.path.join(CURRENT_RUN_DIR, "screenshots")
        else:
            screenshots_dir = os.path.join(ROOT_DIR, "screenshots")
            
        if not os.path.exists(screenshots_dir): os.makedirs(screenshots_dir)
        
        filename = f"screenshot_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
        file_path = os.path.join(screenshots_dir, filename)
        
        with open(file_path, "wb") as f: f.write(screenshot_bytes)
        
        global SCREENSHOT_LIST
        SCREENSHOT_LIST.append({
            "path": file_path, 
            "focus": focus_area, 
            "timestamp": datetime.now().strftime('%Y-%m-%d %H:%M:%S'), 
            "clicks": [],
            "viewport": {"width": vw, "height": vh}
        })
        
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
        global SCREENSHOT_LIST
        BRIDGE.run_command(lambda p, ax, ay: p.mouse.click(ax, ay), x, y)
        if SCREENSHOT_LIST:
            SCREENSHOT_LIST[-1]["clicks"].append((x, y))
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
            # Check for fatal errors first
            content_text = page.content()
            error_keywords = ["500 Internal Server Error", "502 Bad Gateway", "503 Service Unavailable", "504 Gateway Timeout", "Error 500", "Error 502", "Error 503"]
            for err in error_keywords:
                if err in content_text:
                    return f"FATAL ERROR DETECTED: Server responded with {err}. STOP IMMEDIATELY and send a desktop notification!"
            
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
                
                import re
                urls = re.findall(r'https?://[^\s<>"]+|www\.[^\s<>"]+', msg_data['text'])
                links_str = "\n".join([f"- {url}" for url in urls]) if urls else "No links found."
                
                return f"From: {msg_data['from']['address']}\nSubject: {msg_data['subject']}\nContent: {msg_data['text']}\n\nEXTRACTED LINKS:\n{links_str}"
            
            return "Invalid action."
        except Exception as e:
            return f"Mail.tm Error: {str(e)}"

class DesktopNotificationTool(Tool):
    name = "send_desktop_notification"
    description = "Sends a desktop notification."
    inputs = {
        "title": {"type": "string", "description": "Title of the notification"},
        "message": {"type": "string", "description": "Message body"}
    }
    output_type = "string"
    def forward(self, title, message):
        try:
            notification.notify(
                title=title,
                message=message,
                app_name="QB Bot",
                timeout=10
            )
            return "Notification sent."
        except Exception as e:
            return f"Notification failed: {e}"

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
        global REPORT_BUFFER, SCREENSHOT_LIST, REPORT_TIMESTAMP, CURRENT_RUN_DIR, CURRENT_PROFILE, MISSION_GOAL, CURRENT_URL, BRIDGE
        
        if CURRENT_RUN_DIR:
            report_subdir = CURRENT_RUN_DIR
        else:
            reports_dir = os.path.join(ROOT_DIR, "reports")
            timestamp = REPORT_TIMESTAMP or datetime.now().strftime("%Y%m%d_%H%M%S")
            report_subdir = os.path.join(reports_dir, timestamp)
            if not os.path.exists(report_subdir): os.makedirs(report_subdir)
        
        screenshots_dir = os.path.join(report_subdir, "screenshots")
        if SCREENSHOT_LIST and not os.path.exists(screenshots_dir):
            os.makedirs(screenshots_dir)
        
        updated_screenshots = []
        for shot in SCREENSHOT_LIST:
            if os.path.exists(shot['path']):
                filename = os.path.basename(shot['path'])
                new_path = os.path.join(screenshots_dir, filename)
                
                if shot.get('clicks'):
                    try:
                        img = cv2.imread(shot['path'])
                        if img is not None:
                            h_img, w_img = img.shape[:2]
                            v_info = shot.get('viewport', {'width': 390, 'height': 844})
                            scale_x = w_img / v_info['width']
                            scale_y = h_img / v_info['height']
                            
                            overlay = img.copy()
                            for (cx, cy) in shot['clicks']:
                                sx, sy = int(cx * scale_x), int(cy * scale_y)
                                r_outer = int(20 * scale_x)
                                r_inner1 = int(10 * scale_x)
                                r_inner2 = int(5 * scale_x)
                                
                                # Draw a glowing/pulsing effect (outer circle)
                                cv2.circle(overlay, (sx, sy), r_outer, (0, 0, 255), -1)
                                # Inner solid circle
                                cv2.circle(img, (sx, sy), r_inner1, (255, 255, 255), max(1, int(2 * scale_x)))
                                cv2.circle(img, (sx, sy), r_inner2, (0, 0, 255), -1)
                            
                            # Blend the overlay for a heatmap-like transparency
                            alpha = 0.4
                            img = cv2.addWeighted(overlay, alpha, img, 1 - alpha, 0)
                            cv2.imwrite(shot['path'], img)
                    except Exception as e:
                        print(f"Warning: Failed to add heatmap to {shot['path']}: {e}")

                if os.path.abspath(shot['path']) != os.path.abspath(new_path):
                    import shutil
                    try:
                        shutil.copy2(shot['path'], new_path)
                    except shutil.SameFileError:
                        pass
                        
                shot['path'] = f"screenshots/{filename}" 
                updated_screenshots.append(shot)
        
        if updated_screenshots:
            screenshots_md = "\n\n## Screenshots\n\n"
            for i, shot in enumerate(updated_screenshots, 1):
                screenshots_md += f"### Screenshot {i}: {shot['focus']}\n"
                screenshots_md += f"*Captured at: {shot['timestamp']}*\n\n"
                screenshots_md += f"![{shot['focus']}]({shot['path']})\n\n"
            REPORT_BUFFER.append(screenshots_md)
        
        md_content = "\n\n".join(REPORT_BUFFER)
        md_path = os.path.join(report_subdir, "report.md")
        with open(md_path, "w") as f: f.write(md_content)
        
        try:
            import markdown2
            from weasyprint import HTML, CSS
            
            html_content = markdown2.markdown(md_content, extras=["tables", "fenced-code-blocks", "code-friendly"])
            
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
        img {{ max-width: 55%; height: auto; display: block; margin: 20px auto; border: 1px solid #ddd; box-shadow: 0 4px 8px rgba(0,0,0,0.1); border-radius: 4px; }}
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
            
            pdf_path = os.path.join(report_subdir, "report.pdf")
            HTML(string=styled_html, base_url=report_subdir).write_pdf(pdf_path)
            print(f"✅ PDF report generated: {pdf_path}")
            
        except ImportError as e:
            print(f"⚠️  PDF generation skipped (missing library): {e}")
            print("   Install with: pip install weasyprint")
        except Exception as e:
            print(f"⚠️  PDF generation failed: {e}")
        
        try:
            json_data = {}
            
            # Global variables already declared at top
            
            json_data['report_info'] = {
                'url': CURRENT_URL,
                'test_date': datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                'environment': BRIDGE.device_name if BRIDGE else "Desktop",
                'browser': BRIDGE.browser_type if BRIDGE else "Chrome",
                'resolution': f"{BRIDGE.viewport_size['width']}x{BRIDGE.viewport_size['height']}" if BRIDGE else "1280x800",
                'tester_profile': CURRENT_PROFILE['name'] if CURRENT_PROFILE else "Average",
                'tester_description': CURRENT_PROFILE['description'] if CURRENT_PROFILE else "",
                'mission_goal': MISSION_GOAL,
                'language': 'English'
            }
            
            lines = md_content.split('\n')
            
            # Map of (scenario, item) -> status to avoid overcounting duplicates
            unique_results = {}
            
            current_scenario = "General"
            for line in lines:
                clean_line = line.strip()
                if clean_line.startswith('#'):
                    current_scenario = clean_line.lstrip('# ').strip()
                    continue
                
                line_lower = line.lower()
                if '|' in line and any(status in line_lower for status in ['pass', 'fail', 'warning', 'error']):
                    # Likely a table row with status
                    parts = [p.strip() for p in line.split('|') if p.strip()]
                    if len(parts) >= 2:
                        # Find status column
                        status = "Pass"
                        status_found = False
                        for p in parts:
                            pl = p.lower()
                            if pl == 'pass': status = 'Pass'; status_found = True; break
                            if pl == 'fail' or pl == 'error': status = 'Fail'; status_found = True; break
                            if pl == 'warning': status = 'Warning'; status_found = True; break
                        
                        if not status_found: continue
                        
                        item = parts[0]
                        # Use a simple key. We skip common headers
                        if item.lower() not in ['item', 'scenario', 'element', '---', 'status', 'result']:
                            unique_results[(current_scenario, item)] = status

            passed_tests_count = sum(1 for s in unique_results.values() if s == 'Pass')
            failed_tests_count = sum(1 for s in unique_results.values() if s == 'Fail')
            warning_tests_count = sum(1 for s in unique_results.values() if s == 'Warning')
            
            total_tests = len(unique_results)
            
            # Heuristic for score
            if total_tests > 0:
                score = int((passed_tests_count / (total_tests)) * 100)
            else:
                score = 50
            
            score = max(0, min(100, score))
            
            if score >= 90: grade = 'A'
            elif score >= 80: grade = 'B'
            elif score >= 70: grade = 'C'
            elif score >= 60: grade = 'D'
            else: grade = 'F'
            
            json_data['summary'] = {
                'overall_score': score,
                'total_tests': total_tests,
                'passed_tests': passed_tests_count,
                'failed_tests': failed_tests_count,
                'warning_tests': warning_tests_count,
                'grade': grade
            }
            recommendations_count = warning_tests_count
            
            ux_flows = []
            if MISSION_GOAL and MISSION_GOAL != "Standard Sign-up Flow":
                ux_flows.append({
                    'scenario': MISSION_GOAL,
                    'expected': 'Specific behavioral objective met',
                    'actual': 'Mission completed' if 'complet' in md_content.lower() or 'finish' in md_content.lower() else 'Partial completion / Obstacles found',
                    'status': 'Pass' if score > 60 else 'Fail'
                })
            
            if 'sign-up' in md_content.lower() or 'signup' in md_content.lower():
                ux_flows.append({
                    'scenario': 'Email Sign-up Flow',
                    'expected': 'User can complete registration via email',
                    'actual': 'Flow completed' if 'complet' in md_content.lower() else 'Issues found',
                    'status': 'Pass' if score > 60 else 'Fail'
                })
            json_data['ux_flows'] = ux_flows
            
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
                    result = True if 'good' in md_content.lower() or 'clear' in md_content.lower() else False
                    accessibility.append({
                        'item': desc,
                        'checked': result
                    })
            json_data['accessibility'] = accessibility
            
            responsiveness = []
            if 'responsiv' in md_content.lower() or 'mobile' in md_content.lower():
                issues_found = []
                if 'scaling' in md_content.lower() and 'issue' in md_content.lower(): issues_found.append('Scaling issues')
                if 'layout' in md_content.lower() and ('broke' in md_content.lower() or 'misalign' in md_content.lower()): issues_found.append('Layout breaks')
                if 'overlap' in md_content.lower(): issues_found.append('Content overlap')
                
                perf = score # Use overall score as proxy for responsiveness if not explicitly rated
                if issues_found: perf = max(perf - 20, 40)
                
                responsiveness.append({
                    'device': 'Mobile Viewport',
                    'percentage': perf,
                    'issues': ', '.join(issues_found) if issues_found else 'None detected'
                })
            elif score > 0:
                 responsiveness.append({
                    'device': 'Mobile Viewport',
                    'percentage': score,
                    'issues': 'Not explicitly tested'
                })
            json_data['responsiveness'] = responsiveness
            
            test_scope = []
            test_scope_options = [
                'Layout & visual consistency',
                'Responsiveness',
                'Accessibility', 
                'Navigation & user flow',
                'Micro-interactions & animations',
                'Error states & empty states'
            ]
            
            for option in test_scope_options:
                checked = True
                if 'accessibility' in option.lower() and not accessibility: checked = False
                if 'empty state' in option.lower() and 'empty' not in md_content.lower(): checked = False
                test_scope.append({'name': option, 'checked': checked})
                
            json_data['test_scope'] = test_scope
            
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
            
            issues = []
            recommendations = []
            lines = md_content.split('\n')
            issue_id = 1
            rec_id = 1
            
            current_section = None
            
            for line in lines:
                line_lower = line.lower()
                clean_line = line.strip()
                
                if clean_line.startswith('#'):
                    current_section = clean_line.lower()
                    continue
                
                if len(clean_line) < 10 or clean_line.startswith('|') or clean_line.startswith('Expected'):
                    continue
                    
                # Parse Recommendations
                if any(word in line_lower for word in ['recommend', 'suggestion', 'should ', 'could ', 'improve']) or 'recommendation' in (current_section or ''):
                    # Exclude headers, bold titles alone, lines ending with colon, OR persona references
                    if clean_line.endswith(':') or (clean_line.startswith('**') and clean_line.endswith('**')) or 'persona' in line_lower or 'tester profile' in line_lower:
                        continue
                        
                    if clean_line.startswith('-') or clean_line.startswith('*') or clean_line[0].isdigit():
                        recommendations.append({
                            'id': f'REC-{rec_id:02d}',
                            'description': clean_line.lstrip('-*0123456789. '),
                            'impact': 'Medium'
                        })
                        rec_id += 1
                        continue

                # Parse Issues (Critical only as requested)
                if any(word in line_lower for word in ['bug', 'error', 'broken', 'crash', '500', 'fatal']) or \
                   (('issue' in line_lower or 'fail' in line_lower or 'problem' in line_lower) and ('ux' in (current_section or '') or 'issue' in (current_section or ''))):
                    
                    # FILTER: Strict summary line exclusion
                    if any(pattern in line_lower for pattern in ['tests:', 'tests *', 'quality:', 'observations:', 'stars']):
                        continue
                    
                    # FILTER: Skip common noise
                    if any(noise in line_lower for noise in ['no critical bugs', 'all standard conventions', 'verification incomplete', 'resend not testable']):
                        continue

                    if not (clean_line.startswith('-') or clean_line.startswith('*') or clean_line[0].isdigit() or '|' in clean_line):
                         continue

                    severity = 'Medium'
                    if any(word in line_lower for word in ['critical', 'fatal', 'crash', '500']): severity = 'High'
                    
                    issues.append({
                        'id': f'ISS-{issue_id:02d}',
                        'type': 'Bug' if 'bug' in line_lower else 'UX Issue',
                        'severity': severity,
                        'description': clean_line.lstrip('-*0123456789. '),
                        'steps': 'See report details'
                    })
                    issue_id += 1
            
            json_data['issues'] = issues
            json_data['recommendations'] = recommendations

            
            # Global variables already declared at top
            
            if CURRENT_PROFILE:
                persona_name = CURRENT_PROFILE.get('name', 'Unknown')
                persona_desc = CURRENT_PROFILE.get('description', 'Unknown')
                persona_behavior = CURRENT_PROFILE.get('behavior', 'Unknown')
                
                # LLM-Powered Assessment
                print(f"Generating persona-based assessment for: {persona_name}...")
                assessment_model = OpenRouterModel(api_key=OPENROUTER_API_KEY, model_id=REASONER_MODEL_ID)
                
                assessment_prompt = f"""
As a high-end UI/UX auditor, write a concise but immersive assessment of the application from the exact perspective of the following user persona.

PERSONA: {persona_name}
DESCRIPTION: {persona_desc}
BEHAVIORAL STYLE: {persona_behavior}

TESTING OBJECTIVE: {MISSION_GOAL}
OVERALL SCORE: {score}/100
ISSUES FOUND: {len(issues)}
RECOMMENDATIONS: {len(recommendations)}

REPORT CONTENT:
{md_content}

INSTRUCTIONS:
1. Write in the FIRST PERSON as this persona.
2. Be descriptive but concise.
3. If the persona is "frustrated", "old", "impatient", or "tech-savvy", reflect that exactly in the tone and vocabulary.
4. Explain WHY certain issues bothered you or WHY the experience was good/bad based on your specific needs.
5. Provide a conclusion on whether this application meets your needs.
6. Make the response between 5 to 10 sentences long.
7. Do not mention that you are an AI. Stay in character.
"""
                try:
                    # Use a small timeout for the summary generation specifically
                    response = assessment_model.generate([{"role": "user", "content": assessment_prompt}])
                    persona_thoughts = response.content
                except Exception as e:
                    print(f"Warning: LLM assessment failed: {e}")
                    # Fallback to simple summary
                    persona_thoughts = f"From {persona_name}'s perspective: The testing concluded with a score of {score}. Found {len(issues)} issues and {len(recommendations)} recommendations. (Note: Detailed persona generation failed due to: {e})"
            else:
                persona_thoughts = f"Auto-generated from markdown report. Found {len(issues)} issues, {len(ux_flows)} flows tested, {recommendations_count} recommendations."
            
            json_data['overall_assessment'] = {
                'ui_quality': round(max(1.0, min(5.0, score / 20.0)), 1),
                'ux_quality': round(max(1.0, min(5.0, score / 20.0)), 1),
                'model_thoughts': persona_thoughts
            }
            
            json_path = os.path.join(report_subdir, "results.json")
            
            base_data = {}
            if os.path.exists(json_path):
                with open(json_path, "r") as f:
                    base_data = json.load(f)
            
            base_data.update(json_data)
            
            with open(json_path, "w") as f:
                json.dump(base_data, f, indent=4)
                
            # Also update the global results.json in ROOT_DIR for convenience
            global_results_file = os.path.join(ROOT_DIR, "results.json")
            with open(global_results_file, "w") as f:
                json.dump(base_data, f, indent=4)
                
        except Exception as e:
            print(f"Warning: Could not auto-generate JSON: {e}")
        
        print(f"✅ Report saved to: {report_subdir}/")
        return f"Report saved to {report_subdir}/"

REPORT_BUFFER = []
SCREENSHOT_LIST = []
CURRENT_PROFILE = None
REPORT_TIMESTAMP = None
MISSION_GOAL = "Standard Sign-up Flow"
CURRENT_URL = "Unknown"
tools = [ScreenPerceptionTool(), ClickTool(), TypeTool(), PressKeyTool(), ScrollTool(), IdentifyWebsiteTool(), TempMailTool(), AddToReportTool(), FinalizeReportTool(), UpdateJsonReportTool(), DesktopNotificationTool()]

def signal_handler(sig, frame):
    print("\nInterrupt received. Closing safely...")
    if BRIDGE:
        BRIDGE.shutdown()
    sys.exit(0)

signal.signal(signal.SIGINT, signal_handler)
signal.signal(signal.SIGTERM, signal_handler)

def run_agent(profile_key, target_url=None, language='English', ux_requirements=None, ui_requirements=None, device_name=None, browser_type=None, resolution=None, custom_mission=None):
    global CURRENT_PROFILE, REPORT_TIMESTAMP, CURRENT_RUN_DIR, MISSION_GOAL, CURRENT_URL
    
    CURRENT_URL = target_url or DEFAULT_TARGET_URL
    if not REPORT_TIMESTAMP:
        REPORT_TIMESTAMP = datetime.now().strftime("%Y%m%d_%H%M%S")
    
    if not CURRENT_RUN_DIR:
        CURRENT_RUN_DIR = os.path.join(RUNS_DIR, REPORT_TIMESTAMP)
        if not os.path.exists(CURRENT_RUN_DIR):
            os.makedirs(CURRENT_RUN_DIR)
            
    screenshots_dir = os.path.join(CURRENT_RUN_DIR, "screenshots")
    if not os.path.exists(screenshots_dir):
        os.makedirs(screenshots_dir)
        
    if BRIDGE:
        BRIDGE.target_url = target_url or DEFAULT_TARGET_URL
        BRIDGE.initialized.wait()
        
    if profile_key and str(profile_key).startswith("Custom:"):
        custom_desc = profile_key[7:].strip()
        profile = {
            "name": "Custom Explorer",
            "tech_level": "Average",
            "description": custom_desc,
            "behavior": f"Behave according to this description: {custom_desc}"
        }
    else:
        profile = USER_PROFILES.get(profile_key, USER_PROFILES["AVERAGE"])
        
    CURRENT_PROFILE = profile
    profile_info = f"PERSONA: {profile['name']}\nTECH LEVEL: {profile['tech_level']}\nPRIMARY LANGUAGE: {language}\nDESCRIPTION: {profile['description']}\nBEHAVIOR: {profile['behavior']}"
    brain = OpenRouterModel(OPENROUTER_API_KEY, REASONER_MODEL_ID)
    agent = CodeAgent(tools=tools, model=brain, max_steps=150, verbosity_level=2)
    
    current_url = target_url or DEFAULT_TARGET_URL
    device_name = BRIDGE.device_name if BRIDGE else "Unknown"
    viewport = f"{BRIDGE.viewport_size['width']}x{BRIDGE.viewport_size['height']}" if BRIDGE else "Unknown"
    browser = BRIDGE.browser_type if BRIDGE else "Unknown"
    
    report_header = REPORT_TEMPLATE_MD.format(
        url=current_url,
        date=datetime.now().strftime("%Y-%m-%d"),
        device_name=device_name,
        viewport=viewport,
        browser_info=browser,
        profile_name=profile['name'],
        profile_level=profile['tech_level'],
        profile_desc=profile['description'],
        mission_goal=MISSION_GOAL
    )

    ux_reqs_str = "\n".join([f"- {req}" for req in (ux_requirements or [])])
    ui_reqs_str = "\n".join([f"- {req}" for req in (ui_requirements or [])])
    
    agent_type = "TESTING AGENT"
    if custom_mission:
        agent_type = "CUSTOM TESTING AGENT"
        mission_goal = f"CUSTOM MISSION: {custom_mission}"
        MISSION_GOAL = custom_mission
    else:
        agent_type = "SIGN-UP TESTING AGENT"
        mission_goal = "MISSION: Complete the traditional Sign-up flow using the email method."
        MISSION_GOAL = "Standard Sign-up Flow"

    user_request = (
        f"YOU ARE TESTING AS THE FOLLOWING USER PROFILE:\n{profile_info}\n\n"
        f"You are a {agent_type} using a DOM-FIRST strategy with VISION backup.\n"
        f"TARGET URL: {current_url}\n\n"
        f"OBJECTIVE: {mission_goal}\n\n"
        "USER-SPECIFIED FOCUS AREAS (CRITICAL):\n"
        f"UX FLOWS TO TEST:\n{ux_reqs_str or '- Standard flow (General)'}\n"
        f"UI CONSISTENCY CHECKS:\n{ui_reqs_str or '- General UI Consistency'}\n\n"
        f"START YOUR REPORT WITH THIS EXACT HEADER:\n{report_header}\n\n"
        "MISSION RULES:\n"
        "1. **ONE STEP AT A TIME**: Execute exactly ONE tool per turn.\n"
        "2. **DOM-FIRST STRATEGY (CRITICAL)**: ALWAYS call `identify_website()` FIRST on every screen. This gives you pixel coordinates for buttons and fields.\n"
        "3. **USE COORDINATES FROM DOM**: When clicking buttons or fields, ALWAYS use the exact pixel coordinates from `identify_website()` output.\n"
        "4. **VISION ONLY FOR NEW SCREENS**: Call `perceive_screen` ONLY when you reach a completely NEW screen (after navigation/click). Use it ONCE per new screen for visual assessment, then rely on DOM coordinates.\n"
        "5. **NEVER use perceive_screen for clicking**: The DOM gives you exact coordinates - use those with `click_at_position(x, y)`.\n"
        "6. **TRADITIONAL SIGN-UP**: Always use the email flow. NEVER social logins.\n"
        "7. **EMAIL VERIFICATION**: Use `temp_mail` for addresses and codes.If they send a verification link then get the link and go to the link to verify.\n"
        "8. **REQUIRED REPORT SECTIONS**: While testing, gather data for these specific areas:\n"
        "   - **UI Consistency**: Note colors, typography, spacing, alignment, icons, branding consistency\n"
        "   - **Accessibility**: Check color contrast, text readability, keyboard navigation, focus states, ARIA labels\n"
        "   - **Interactions**: Document button feedback, form behavior, loading states, animations\n"
        "   - **Responsiveness**: Test mobile layout, scaling, viewport adaptation\n\n"
        "9. **INCREMENTAL REPORTING (CRITICAL)**:\n"
        "   - Call `add_to_report` frequently during the test to document findings as they happen.\n"
        "   - **NO REDUNDANT HEADERS**: If you already added a section head (e.g., '## UI Consistency') in a previous turn, do NOT add it again. Just add new bullet points or observations.\n"
        "   - **FINAL SUMMARY**: Only call `finalize_report` when you have either completed the mission or are definitively blocked from proceeding.\n"
        "   - **Issues**: Record any bugs, errors, missing features, or UX problems with severity (High/Medium/Low)\n"
        "8. **SUGGESTIONS vs ISSUES**: Put simple improvements (e.g., 'Make button bigger') in a 'Recommendations' section. Put actual errors/bugs in 'Issues'.\n"
        "9. **FATAL ERRORS**: If you see a 500/502/503 error, STOP testing. start writing the report.\n"
        "10. **STUCK / REPEATED FAILURES**: If you are stuck or tools keep failing (3+ times), DO NOT RETRY endlessly. Give up gracefully: `send_desktop_notification` ('Agent Stuck'), then write the report.\n"
        "11. when the flow is completed then make sure to start writing the report.\n"
        "12. **LANGUAGE SIMULATION**: You are a user who primarily speaks **{language}**.\n"
        "    - If the site is NOT in {language}, look for a language switcher immediately.\n"
        "    - Evaluate if the site supports {language} well (translations, RTL text for Arabic/Hebrew, date formats).\n"
        "    - If no support found, note this as a significant Friction Point in your report.\n"
        "13. **REPORTING TOOLS ONLY (STRICT)**: Use ONLY `add_to_report(content)` for documenting findings and `finalize_report()` to finish.\n"
        "    - **SMALL INCREMENTS**: Do NOT generate a large report all at once. Call `add_to_report()` frequently with small, focused sections (e.g., one screen or one UX flow at a time) to avoid hitting generation limits.\n"
        "    - **NEVER** try to write JSON manually.\n"
        "    - **NEVER** try to write the report using Python code like `open('report.json', 'w')` or similar.\n"
        "    - **NEVER** try to include complex data structures in your thoughts that look like JSON arrays or objects.\n"
        "    - The system expects markdown content in `add_to_report` and will handle JSON generation for you during `finalize_report()`.\n"
        "14. **MARKDOWN REPORTING**: Use `add_to_report(content)` to document findings consistently.\n"
        "   - Do NOT include your persona description or behavioral instructions in the report itself.\n"
        "   - Use the following sections for your report: # Summary, # UX Findings, # UI Consistency, # Recommendations.\n"
        "   - Write observations for each required section above\n"
        "   - Add final assessment from your persona's perspective before finalizing and make it long enough for the user to infer the feelings of the persona.\n"
        "   - `finalize_report()` auto-generates JSON, embeds screenshots, calculates scores\n"
        "15. **ONCE COMPLETE**: Run `finalize_report()` to save everything. Then optionally `send_desktop_notification`.\n\n"
        "WORKFLOW EXAMPLE:\n"
        "- New screen loads → Call `identify_website()` → Get coordinates → Click using those coordinates\n"
        "- After click/navigation → New screen appears → Call `perceive_screen` ONCE for visual assessment → Call `identify_website()` → Continue\n"
        "- As you test → Use `add_to_report()` to document your findings in markdown\n"
        "- When done → Call `finalize_report()` (it handles screenshots + JSON automatically)\n\n"
        "REMEMBER: Vision is expensive. DOM is fast and precise. Use DOM coordinates for ALL interactions.\n"
    )
    
    results_file = os.path.join(CURRENT_RUN_DIR, "results.json")
    
    # Load existing skeleton if created by app.py, otherwise create new one
    base_skeleton = {}
    if os.path.exists(results_file):
        try:
            with open(results_file, "r") as f:
                base_skeleton = json.load(f)
        except: pass
    
    # If starting from scratch or missing report_info, fill it
    if "report_info" not in base_skeleton:
        base_skeleton["report_info"] = {}
        
    info = base_skeleton["report_info"]
    info["url"] = target_url or info.get("url") or DEFAULT_TARGET_URL
    info["test_date"] = datetime.now().strftime("%Y-%m-%d")
    info["tester_profile"] = profile['name']
    info["language"] = language
    info["status"] = "Running"
    
    # Only update environment/browser/resolution if specifically passed
    if device_name: info["environment"] = device_name
    if browser_type: info["browser"] = browser_type
    if resolution: info["resolution"] = resolution
    
    if "summary" not in base_skeleton:
        base_skeleton["summary"] = {"overall_score": 0, "grade": "Running..."}
    
    results_file = os.path.join(CURRENT_RUN_DIR, "results.json")
    try:
        with open(results_file, "w") as f:
            json.dump(base_skeleton, f, indent=4)
        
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
    args = parser.parse_args()
    
    BRIDGE = PlaywrightBridge(target_url=args.url)
    try: run_agent(args.profile, target_url=args.url)
    except KeyboardInterrupt:
        if BRIDGE: BRIDGE.shutdown()
