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

            launch_args = [
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-dev-shm-usage",
                "--use-gl=desktop", # Helps sometimes with rendering checks
            ]
            
            print(f"DEBUG: extension_path = {extension_path}")
            ext_dirs = []
            if os.path.exists(extension_path):
                print(f"DEBUG: Extension directory exists: {extension_path}")
                for entry in os.scandir(extension_path):
                    if entry.is_dir():
                        manifest_path = os.path.join(entry.path, "manifest.json")
                        print(f"DEBUG: Checking {entry.name} for manifest.json...")
                        if os.path.exists(manifest_path):
                            abs_path = os.path.abspath(entry.path)
                            ext_dirs.append(abs_path)
                            print(f"✅ DEBUG: Found valid extension: {entry.name} at {abs_path}")
                        else:
                            print(f"❌ DEBUG: Skipping {entry.name} (no manifest.json found)")
                    else:
                        print(f"DEBUG: Skipping {entry.name} (not a directory)")
            else:
                print(f"❌ DEBUG: Extension directory does not exist: {extension_path}")
            
            if ext_dirs:
                ext_str = ",".join(ext_dirs)
                print(f"\n{'='*80}")
                print(f"🔌 LOADING {len(ext_dirs)} EXTENSION(S):")
                for ext in ext_dirs:
                    print(f"   - {os.path.basename(ext)}")
                print(f"{'='*80}\n")
                launch_args.extend([
                        f"--disable-extensions-except={ext_str}",
                        f"--load-extension={ext_str}",
                    ])
            else:
                print(f"⚠️  WARNING: No valid extensions found in {extension_path}")
            
            device_config = {
                "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36", # Real UA
                "viewport": {"width": 1280, "height": 800},
                "device_scale_factor": 1,
                "is_mobile": False,
                "has_touch": False,
            }

            if self.device_name in p.devices:
                device_config = p.devices[self.device_name].copy()
            elif self.device_name in ["iOS", "Mobile"]:
                device_config = p.devices["iPhone 12"].copy()
            elif self.device_name == "Android":
                device_config = p.devices["Pixel 5"].copy()
            
            if "x" in self.resolution:
                try:
                    w, h = map(int, self.resolution.split("x"))
                    device_config["viewport"] = {"width": w, "height": h}
                    # If viewport is small, ensure mobile flags are set if not already
                    if w < 768:
                        device_config["is_mobile"] = device_config.get("is_mobile", True)
                        device_config["has_touch"] = device_config.get("has_touch", True)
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
                chromium_sandbox=False,  # Required for extensions to load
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
            # Bot evasion script
            stealth_js = """
            Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
            Object.defineProperty(navigator, 'languages', { get: () => ['en-US', 'en'] });
            Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3, 4, 5] });
            """
            
            try:
                page.add_init_script(stealth_js)
                page.add_init_script(click_vis_js)
                page.goto(self.target_url, timeout=45000)
                page.wait_for_load_state("load", timeout=20000)
            except Exception as e:
                print(f"Warning: Page load timed out or had issues: {e}. Proceeding anyway...")
            
            time.sleep(5)
            
            self.page = page
            # Native popup blocker: close any popups immediately
            page.on("popup", lambda p: p.close())
            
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
- **Language**: {language}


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
    
    question = (
        f"<image>\n"
        f"Act as a highly critical UI/UX Quality Assurance auditor. Analyze this mobile screen with a 'zero-tolerance' for visual flaws.\n"
        f"Focus specifically on: {prompt}\n\n"
        f"CRITICAL CHECKS:\n"
        f"1. **Floating Elements**: Look for text or icons that seem 'lost' or floating outside of their containers/buttons.\n"
        f"2. **Alignment & Spacing**: Identify any components that are slightly misaligned, overlapping, or have inconsistent padding.\n"
        f"3. **Artifacts**: Point out any 'weird' looking buttons, broken textures, or text that appears where it shouldn't.\n"
        f"4. **Visual Hierarchy**: Note if any important information is being overshadowed by less important elements.\n\n"
        f"Be brutally honest and specific about any visual inconsistencies you find."
    )
    generation_config = dict(max_new_tokens=512, do_sample=False)
    
    try:
        response = vision_model.chat(vision_tokenizer, pixel_values, question, generation_config)
        return f"Crirical Visual Analysis: {response}"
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
    description = "Extracts comprehensive coordinates and semantic info from the live DOM (buttons, links, fields, headings)."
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
            
            # Improved extraction script
            extract_script = """
            () => {
                const results = [];
                const searchTags = ['button', 'a', 'input', 'textarea', 'select', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', '[role="button"]', '[role="link"]'];
                
                const elements = document.querySelectorAll(searchTags.join(','));
                
                elements.forEach(el => {
                    const rect = el.getBoundingClientRect();
                    // Basic visibility check
                    if (rect.width > 0 && rect.height > 0 && window.getComputedStyle(el).visibility !== 'hidden' && el.offsetParent !== null) {
                        const tag = el.tagName.toLowerCase();
                        const role = el.getAttribute('role') || "";
                        const type = el.getAttribute('type') || "";
                        
                        let text = "";
                        if (tag === 'input' && (type === 'submit' || type === 'button')) text = el.value;
                        else text = el.innerText || el.getAttribute('placeholder') || el.getAttribute('aria-label') || el.getAttribute('title') || el.value || "";
                        
                        text = text.trim().substring(0, 50); // Cap text length
                        
                        results.append({
                            tag,
                            text,
                            role,
                            x: Math.round(rect.left + rect.width / 2),
                            y: Math.round(rect.top + rect.height / 2)
                        });
                    }
                });
                return results;
            }
            """
            try:
                # Use a slightly more robust version of results.append for older JS environments if needed, 
                # but results.push is standard. Let's fix append to push.
                extract_script = extract_script.replace('.append(', '.push(')
                
                dom_elements = page.evaluate(extract_script)
                
                if not dom_elements:
                    return "No significant interactive elements or structure found via DOM extraction."
                
                res = "DOM Analysis Results:\n\n"
                
                # Group by category for readability
                headings = [e for e in dom_elements if e['tag'].startswith('h')]
                interactives = [e for e in dom_elements if not e['tag'].startswith('h')]
                
                if headings:
                    res += "PAGE STRUCTURE:\n"
                    for h in headings:
                        res += f"- [{h['tag']}] {h['text']} at ({h['x']}, {h['y']})\n"
                    res += "\n"
                
                if interactives:
                    res += "INTERACTIVE ELEMENTS:\n"
                    for i in interactives[:40]: # Show more elements now
                        role_str = f" [{i['role']}]" if i['role'] else ""
                        res += f"- {i['tag']}{role_str}: \"{i['text']}\" at ({i['x']}, {i['y']})\n"
                
                return res
            except Exception as e:
                return f"Error during DOM extraction: {e}"
        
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

class FollowVerificationLinkTool(Tool):
    name = "follow_verification_link"
    description = "Opens a verification link in a new tab, waits for it to load, then closes it to return to the original page."
    inputs = {"url": {"type": "string", "description": "The verification URL to visit."}}
    output_type = "string"

    def forward(self, url: str):
        def verify_link(page, verify_url):
            new_page = page.context.new_page()
            try:
                new_page.goto(verify_url, wait_until="networkidle", timeout=60000)
                time.sleep(5) # Brief wait for any redirects or state updates
                new_page.close()
                return f"Verification link {verify_url} visited and tab closed."
            except Exception as e:
                try: new_page.close()
                except: pass
                return f"Error during verification: {str(e)}"
        
        return BRIDGE.run_command(verify_link, url)

class DesktopNotificationTool(Tool):
    name = "send_desktop_notification"
    description = "Sends a desktop notification and a WhatsApp message via CallMeBot."
    inputs = {
        "title": {"type": "string", "description": "Title of the notification"},
        "message": {"type": "string", "description": "Message body"}
    }
    output_type = "string"
    def forward(self, title, message):
        try:
            # Desktop Notification
            try:
                notification.notify(
                    title=title,
                    message=message,
                    app_name="QB Bot",
                    timeout=10
                )
                desktop_status = "Desktop sent."
            except Exception as de:
                desktop_status = f"Desktop failed: {de}"

            # WhatsApp Notification
            try:
                import requests as req
                params = {
                    "phone": "60182360513",
                    "text": f"*{title}*\n{message}",
                    "apikey": "2174324"
                }
                wa_resp = req.get("https://api.callmebot.com/whatsapp.php", params=params, timeout=10)
                wa_resp.raise_for_status()
                whatsapp_status = "WhatsApp sent."
            except Exception as we:
                whatsapp_status = f"WhatsApp failed: {we}"

            return f"Notification Result: {desktop_status}, {whatsapp_status}"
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
                    except Exception:
                        pass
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
        
        # --- SCORING LOGIC ---
        try:
            # 1. Parse Issues to calculate score
            import re
            score = 100
            issues_section = re.search(r"## \d+\.\s*Issues.*?(?:Steps|Steps to Reproduce).*?\|(.*?)(?:##|$)", md_content, re.DOTALL | re.IGNORECASE)
            
            if issues_section:
                # Find all rows in the table
                rows = re.findall(r"\|\s*(ISS-\d+)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|", issues_section.group(1))
                if not rows:
                     rows = re.findall(r"\|\s*(\w+-\d+)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|", issues_section.group(1))
                
                for r in rows:
                    if "---" in r[0]: continue
                    severity = r[2].strip().lower()
                    
                    if "high" in severity:
                        score -= 10
                    elif "medium" in severity:
                        score -= 5
                    elif "low" in severity:
                        score -= 2
                    else:
                        score -= 5 # Default for unknown severity
            
            # Clamp score
            score = max(0, min(100, score))
            
            # 2. Calculate Grade
            grade = "F"
            if score >= 90: grade = "A"
            elif score >= 80: grade = "B"
            elif score >= 70: grade = "C"
            elif score >= 60: grade = "D"
            
            # 3. Replace Placeholders (DEPRECATED: Agent generates this now)
            # md_content = md_content.replace("[Overall Score 0-100]", str(score))
            # md_content = md_content.replace("[Grade A-F]", grade)
            
            # print(f"✅ Calculated Score: {score}, Grade: {grade}")
            
        except Exception as e:
            print(f"⚠️ Error calculating score: {e}")
            # Fallback
            # md_content = md_content.replace("[Overall Score 0-100]", "N/A")
            # md_content = md_content.replace("[Grade A-F]", "N/A")
        # ---------------------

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
        
        return f"Report saved to {report_subdir}/"
        return f"Report saved to {report_subdir}/"

class InitializeReportTool(Tool):
    name = "initialize_report"
    description = "Initializes the report with the standard header and metadata. Call this AT THE START of your mission."
    inputs = {}
    output_type = "string"

    def forward(self):
        global REPORT_BUFFER, CURRENT_PROFILE, MISSION_GOAL, CURRENT_URL, BRIDGE, REPORT_TEMPLATE_MD
        
        if len(REPORT_BUFFER) > 0:
            return "Report already initialized or contains data."
            
        # Gather metadata
        device_name = BRIDGE.device_name if BRIDGE else "Unknown"
        viewport = f"{BRIDGE.viewport_size['width']}x{BRIDGE.viewport_size['height']}" if BRIDGE else "Unknown"
        browser = BRIDGE.browser_type if BRIDGE else "Unknown"
        
        profile_name = CURRENT_PROFILE.get('name', 'Unknown') if CURRENT_PROFILE else "Unknown"
        profile_level = CURRENT_PROFILE.get('tech_level', 'Unknown') if CURRENT_PROFILE else "Unknown"
        profile_desc = CURRENT_PROFILE.get('description', 'Unknown') if CURRENT_PROFILE else "Unknown"
        
        header = REPORT_TEMPLATE_MD.format(
            url=CURRENT_URL,
            date=datetime.now().strftime("%Y-%m-%d"),
            device_name=device_name,
            viewport=viewport,
            browser_info=browser,
            profile_name=profile_name,
            profile_level=profile_level,
            profile_desc=profile_desc,
            mission_goal=MISSION_GOAL
        )
        
        REPORT_BUFFER.append(header)
        return "Report initialized with standard header."

class StructureReportTool(Tool):
    name = "structure_report"
    description = "Converts the finalized Markdown report into structured JSON data using Regex parsing. Call this IMMEDIATELY after finalize_report."
    inputs = {}
    output_type = "string"

    def forward(self):
        global REPORT_BUFFER, CURRENT_PROFILE, MISSION_GOAL, CURRENT_RUN_DIR, ROOT_DIR
        import re
        
        if not REPORT_BUFFER:
            return "Error: No report content found. Did you write any checks with add_to_report?"
            
        md_content = "\n".join(REPORT_BUFFER)
        print("Extracting structured data via Regex (StructureReportTool)...")
        
        extracted_data = {
            "summary": {"overall_score": 0, "grade": "N/A"},
            "report_info": {},
            "ux_flows": [],
            "ui_consistency": [],
            "accessibility": [],
            "responsiveness": [],
            "issues": [],
            "recommendations": [],
            "interactions": [],
            "overall_assessment": {"ui_quality": 0, "ux_quality": 0, "model_thoughts": ""}
        }
        
        try:
            # 1. SUMMARY
            # Try specific header first
            score_match = re.search(r"\*\*Overall Score\*\*:\s*(\d+)", md_content)
            grade_match = re.search(r"\*\*Grade\*\*:\s*([A-F])", md_content)
            if score_match: extracted_data["summary"]["overall_score"] = int(score_match.group(1))
            if grade_match: extracted_data["summary"]["grade"] = grade_match.group(1)
            
            # Fallback for score if missing or 0 (often agent puts it at the end)
            if not score_match:
                alt_score = re.search(r"Score.*?:.*?(\d+)/100", md_content, re.IGNORECASE)
                if not alt_score:
                    alt_score = re.search(r"Score.*?:.*?(\d+)/10", md_content, re.IGNORECASE)
                    if alt_score: extracted_data["summary"]["overall_score"] = int(alt_score.group(1)) * 10
                else:
                    extracted_data["summary"]["overall_score"] = int(alt_score.group(1))

            # 1.5. REPORT INFO (Header section)
            # Extract metadata from "## 1. Report Information"
            report_info = {}
            url_match = re.search(r"\*\*URL\*\*:\s*(.+)", md_content)
            if url_match: report_info["url"] = url_match.group(1).strip()
            
            date_match = re.search(r"\*\*Test Date\*\*:\s*(.+)", md_content)
            if date_match: report_info["test_date"] = date_match.group(1).strip()
            
            env_match = re.search(r"\*\*Environment\*\*:\s*(.+)", md_content)
            if env_match: report_info["environment"] = env_match.group(1).strip()
            
            res_match = re.search(r"\*\*Resolution\*\*:\s*(.+)", md_content)
            if res_match: report_info["resolution"] = res_match.group(1).strip()
            
            browser_match = re.search(r"\*\*Browser\*\*:\s*(.+)", md_content)
            if browser_match: report_info["browser"] = browser_match.group(1).strip()
            
            profile_match = re.search(r"\*\*Tester Profile\*\*:\s*(.+)", md_content)
            if profile_match: report_info["tester_profile"] = profile_match.group(1).strip()
            
            persona_match = re.search(r"\*\*Tester Persona\*\*:\s*(.+)", md_content)
            if persona_match: report_info["tester_description"] = persona_match.group(1).strip()
            
            goal_match = re.search(r"\*\*Testing Objective\*\*:\s*(.+)", md_content)
            if goal_match: report_info["mission_goal"] = goal_match.group(1).strip()
            
            lang_match = re.search(r"\*\*Language\*\*:\s*(.+)", md_content)
            if lang_match: report_info["language"] = lang_match.group(1).strip()
            
            extracted_data["report_info"] = report_info

            # 2. UX FLOWS (Table)
            # Find table under "## 3. UX Flow"
            ux_section = re.search(r"## 3\. UX Flow.*?\|\s*Status\s*\|(.*?)(?:##|$)", md_content, re.DOTALL)
            if ux_section:
                rows = re.findall(r"\|\s*(.*?)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|", ux_section.group(1))
                for r in rows:
                    if "..." in r[0] or "Scenario" in r[0] or "---" in r[0]: continue # Skip placeholders and headers
                    extracted_data["ux_flows"].append({
                        "scenario": r[0].strip(),
                        "expected": r[1].strip(),
                        "actual": r[2].strip(),
                        "status": r[3].strip()
                    })

            # 4. RESPONSIVENESS (Table)
            # Table: | Device | Scale/Status | Issues |  OR just | Device | Score% |
            # We'll support a generic 2+ column table specifically under ## 4. Responsiveness
            resp_section = re.search(r"## 4\.\s*Responsiveness.*?\|(.*?)(?:##|$)", md_content, re.DOTALL | re.IGNORECASE)
            if resp_section:
                # Try to capture | Device | Percentage | ...
                rows = re.findall(r"\|\s*(.*?)\s*\|\s*(\d+(?:\.\d+)?%?)\s*\|", resp_section.group(1))
                if rows:
                    for r in rows:
                        if "---" in r[0] or "Device" in r[0]: continue
                        device = r[0].strip()
                        pct_str = r[1].strip().replace('%', '')
                        try:
                            pct = float(pct_str)
                        except:
                            pct = 0
                        extracted_data["responsiveness"].append({"device": device, "percentage": pct})
                else:
                    # Fallback if table is different, just look for lists of "Device: Score"
                    items = re.findall(r"[-*]\s*(.*?):\s*(\d+)%", resp_section.group(1))
                    for item in items:
                         extracted_data["responsiveness"].append({"device": item[0].strip(), "percentage": float(item[1])})

            # 5. UI CONSISTENCY (Table)
            # Expected: | Item | Status | Notes |
            ui_section = re.search(r"## 5\.\s*UI Consistency.*?\|\s*Notes\s*\|(.*?)(?:##|$)", md_content, re.DOTALL | re.IGNORECASE)
            if ui_section:
                rows = re.findall(r"\|\s*(.*?)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|", ui_section.group(1), re.IGNORECASE)
                for r in rows:
                    if "---" in r[0]: continue
                    extracted_data["ui_consistency"].append({
                        "item": r[0].strip(),
                        "status": r[1].strip().lower(),
                        "notes": r[2].strip()
                    })

            # 6. ACCESSIBILITY (Checklist or Table)
            # Supported: [x] Item, - [ ] Item, or Table
            acc_section = re.search(r"## 6\.\s*Accessibility(.*?)(?:##|$)", md_content, re.DOTALL | re.IGNORECASE)
            if acc_section:
                content = acc_section.group(1)
                # Check for checklist items: "- [x] Text..." or "- [ ] Text..."
                checklist_items = re.findall(r"-\s*\[([ xX])\]\s*(.*?)(?:\n|$)", content)
                for mark, text in checklist_items:
                    is_checked = mark.lower() == 'x'
                    extracted_data["accessibility"].append({
                        "item": text.strip(),
                        "checked": is_checked,
                        "status": "pass" if is_checked else "fail"
                    })
            
            # 7. INTERACTION & FEEDBACK (Table)
            # Expected: | Element | Expected | Result |
            int_section = re.search(r"## 7\.\s*Interaction.*?\|\s*Result\s*\|(.*?)(?:##|$)", md_content, re.DOTALL | re.IGNORECASE)
            if int_section:
                rows = re.findall(r"\|\s*(.*?)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|", int_section.group(1))
                for r in rows:
                    if "---" in r[0] or "Element" in r[0]: continue
                    extracted_data["interactions"].append({
                        "element": r[0].strip(),
                        "expected": r[1].strip(),
                        "result": r[2].strip().lower() # usually 'pass' 'fail' 'hover works' etc
                    })

            # 8. ISSUES (Table)
            issues_section = re.search(r"## \d+\.\s*Issues.*?(?:Steps|Steps to Reproduce).*?\|(.*?)(?:##|$)", md_content, re.DOTALL | re.IGNORECASE)
            if issues_section:
                rows = re.findall(r"\|\s*(ISS-\d+)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|", issues_section.group(1))
                if not rows:
                     rows = re.findall(r"\|\s*(\w+-\d+)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|", issues_section.group(1))
                
                for r in rows:
                    if "---" in r[0]: continue
                    extracted_data["issues"].append({
                        "id": r[0].strip(),
                        "type": r[1].strip(),
                        "severity": r[2].strip(),
                        "description": r[3].strip(),
                        "steps": r[4].strip()
                    })

            # 9. RECOMMENDATIONS (Table)
            rec_section = re.search(r"## \d+\.\s*Recommendations.*?\|\s*Impact\s*\|(.*?)(?:##|$)", md_content, re.DOTALL | re.IGNORECASE)
            if rec_section:
                rows = re.findall(r"\|\s*(REC-\d+)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|", rec_section.group(1))
                if not rows:
                     rows = re.findall(r"\|\s*(\w+-\d+)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|", rec_section.group(1))
                
                for r in rows:
                    if "---" in r[0]: continue
                    extracted_data["recommendations"].append({
                        "id": r[0].strip(),
                        "description": r[1].strip(),
                        "impact": r[2].strip()
                    })
            
            # 6. OVERALL ASSESSMENT
            ui_match = re.search(r"\*\*UI Quality\*\*:\s*\[?(\d+(?:\.\d+)?)\s*(?:Stars?|/5)?", md_content, re.IGNORECASE)
            ux_match = re.search(r"\*\*UX Quality\*\*:\s*\[?(\d+(?:\.\d+)?)\s*(?:Stars?|/5)?", md_content, re.IGNORECASE)
            
            if ui_match: extracted_data['overall_assessment']['ui_quality'] = float(ui_match.group(1))
            if ux_match: extracted_data['overall_assessment']['ux_quality'] = float(ux_match.group(1))
            
            # Persona Thoughts (Extract from dedicated section)
            # Try multiple patterns to capture comprehensive model thoughts
            model_thoughts = ""
            
            # 1. PRIORITY: Try to grab the dedicated "## 11. Persona Thoughts" section
            persona_section = re.search(r"## 11\.\s*Persona Thoughts\s*(.*?)(?:##|$)", md_content, re.DOTALL | re.IGNORECASE)
            if persona_section:
                model_thoughts = persona_section.group(1).strip()
            
            # 2. Fallback: Try "From X's Perspective" block
            if not model_thoughts:
                persona_thought_match = re.search(r"\*\*From .*? Perspective.*?\*\*:\s*(.*?)(?:##|$)", md_content, re.DOTALL)
                if persona_thought_match:
                    model_thoughts = persona_thought_match.group(1).strip()
            
            # 3. Fallback: Try "General Observations" section
            if not model_thoughts:
                obs_match = re.search(r"\*\*General Observations.*?\*\*:\s*(.*?)(?:##|\*\*|$)", md_content, re.DOTALL)
                if obs_match:
                    model_thoughts = obs_match.group(1).strip()
            
            # 4. Fallback: Try to extract from "## 10. Overall Assessment" section
            if not model_thoughts:
                overall_section = re.search(r"## 10\.\s*Overall Assessment(.*?)(?:##|$)", md_content, re.DOTALL | re.IGNORECASE)
                if overall_section:
                    section_content = overall_section.group(1).strip()
                    # Remove the UI/UX quality ratings to get just the narrative
                    cleaned = re.sub(r"\*\*UI Quality\*\*:.*?\n", "", section_content)
                    cleaned = re.sub(r"\*\*UX Quality\*\*:.*?\n", "", cleaned)
                    cleaned = re.sub(r"\[.*?\]", "", cleaned)  # Remove star ratings
                    model_thoughts = cleaned.strip()
            
            # 5. Final fallback: Use persona name
            if not model_thoughts:
                persona_name = CURRENT_PROFILE.get('name', 'Unknown') if CURRENT_PROFILE else "Agent"
                model_thoughts = f"Evaluation completed by {persona_name}. Detailed observations not captured in structured format."
            
            extracted_data['overall_assessment']['model_thoughts'] = model_thoughts

            # Save to JSON
            report_subdir = os.path.join(CURRENT_RUN_DIR, "reports")
            if not os.path.exists(report_subdir): os.makedirs(report_subdir)
            json_path = os.path.join(report_subdir, "results.json")
            
            base_data = {}
            if os.path.exists(json_path):
                with open(json_path, "r") as f:
                    base_data = json.load(f)
            
            base_data.update(extracted_data)
            
            with open(json_path, "w") as f:
                json.dump(base_data, f, indent=4)
                
            # Also update the global results.json in ROOT_DIR
            global_results_file = os.path.join(ROOT_DIR, "results.json")
            with open(global_results_file, "w") as f:
                json.dump(base_data, f, indent=4)
                
            print(f"✅ Regex Extraction successful. Found {len(extracted_data['issues'])} issues, {len(extracted_data['recommendations'])} recommendations.")
            return "Successfully extracted JSON data via Regex and saved results.json."

        except Exception as e:
            print(f"⚠️ StructureReportTool (Regex) Failed: {e}")
            import traceback
            traceback.print_exc()
            return f"Error extracting JSON: {e}. Please try calling structure_report() again."

class FinalizeReportTool(Tool):
    name = "finalize_report"
    description = "Saves the current markdown report to a file and generates a PDF. Does NOT generate JSON."
    inputs = {}
    output_type = "string"

    def forward(self, ):
        global REPORT_BUFFER, SCREENSHOT_LIST, CURRENT_RUN_DIR
        
        if not REPORT_BUFFER:
            return "Report buffer is empty. Use add_to_report first."
            
        report_subdir = os.path.join(CURRENT_RUN_DIR, "reports")
        if not os.path.exists(report_subdir):
            os.makedirs(report_subdir)
            
        md_path = os.path.join(report_subdir, "report.md")
        md_content = "\n".join(REPORT_BUFFER)
        
        # Inject screenshots into markdown
        if SCREENSHOT_LIST:
            md_content += "\n\n## Captured Evidence\n"
            for i, shot in enumerate(SCREENSHOT_LIST):
                # shot is a dict: {'path': ..., 'timestamp': ...}
                shot_path = shot.get('path', '')
                if not shot_path: continue
                
                # Assuming shot_path is already the final path within the run directory
                # Make it relative to the report_subdir for markdown linking
                try:
                    rel_path = os.path.relpath(shot_path, report_subdir)
                    md_content += f"![Screenshot {i+1}]({rel_path})\n"
                except Exception as e:
                    print(f"Warning: Could not link screenshot {shot_path}: {e}")
        
        with open(md_path, "w") as f:
            f.write(md_content)
        
        # Generate PDF
        try:
            from weasyprint import HTML
            import markdown
            
            html_content = markdown.markdown(md_content, extensions=['tables', 'fenced_code'])
            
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
            
        except Exception as e:
            print(f"⚠️  PDF generation failed: {e}")
        
        return "Report MD and PDF saved. NOW YOU MUST CALL `structure_report()` to generate the JSON data."

REPORT_BUFFER = []
SCREENSHOT_LIST = []
CURRENT_PROFILE = None
REPORT_TIMESTAMP = None
MISSION_GOAL = "Standard Sign-up Flow"
CURRENT_URL = "Unknown"
tools = [ScreenPerceptionTool(), ClickTool(), TypeTool(), PressKeyTool(), ScrollTool(), IdentifyWebsiteTool(), TempMailTool(), FollowVerificationLinkTool(), AddToReportTool(), InitializeReportTool(), FinalizeReportTool(), StructureReportTool(), UpdateJsonReportTool(), DesktopNotificationTool()]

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
        mission_goal=MISSION_GOAL,
        language=language
    )
    
    # Pre-fill report buffer with header so agent doesn't need to do it
    REPORT_BUFFER.append(report_header)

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
        f"LANGUAGE CONTEXT: You are a native speaker of {language}. Navigate and assess the website from this cultural and linguistic perspective. \n\n"
        "USER-SPECIFIED FOCUS AREAS (CRITICAL):\n"
        f"UX FLOWS TO TEST:\n{ux_reqs_str or '- Standard flow (General)'}\n"
        f"UI CONSISTENCY CHECKS:\n{ui_reqs_str or '- General UI Consistency'}\n\n"
        "MISSION RULES:\n"
        "1. **CODE FORMATTING (CRITICAL)**: You MUST enclose all code/tool calls in <code> and </code> tags. DO NOT use markdown backticks for code execution.\n"
        "2. **ABSOLUTELY ONE STEP AT A TIME (CRITICAL)**: Execute EXACTLY ONE tool per turn. DO NOT plan multiple steps ahead. DO NOT write lists of future actions.\n"
        "   - Execute ONE action\n"
        "   - STOP and wait for the result\n"
        "   - Check the new state with identify_website()\n"
        "   - Then decide the NEXT single action\n"
        "   - NEVER write code like 'click_at_position(x, y)' followed by 'type_text()' - these MUST be separate turns\n"
        "3. **DOM-FIRST STRATEGY (CRITICAL)**: ALWAYS call `identify_website()` FIRST on every screen AND after EVERY action (click, type, scroll).\n"
        "   - After clicking: call identify_website() to see what changed\n"
        "   - After typing: call identify_website() to see new state\n"
        "   - After scrolling: call identify_website() to see new elements\n"
        "4. **USE COORDINATES FROM DOM**: When clicking buttons or fields, ALWAYS use the exact pixel coordinates from the MOST RECENT `identify_website()` output.\n"
        "5. **VISION ONLY FOR NEW SCREENS**: Call `perceive_screen` ONLY when you reach a completely NEW screen (after navigation/click). Use it ONCE per new screen for visual assessment, then rely on DOM coordinates. make sure to capture each screen.\n"
        "6. **NEVER use perceive_screen for clicking**: The DOM gives you exact coordinates - use those with `click_at_position(x, y)`.\n"
        "7. **TRADITIONAL SIGN-UP**: Always use the email flow. NEVER social logins.\n"
        "8. **EMAIL VERIFICATION**: Use `temp_mail` for addresses and codes.If they send a verification link then get the link and go to the link to verify.\n"
        "9. **REQUIRED REPORT SECTIONS**: While testing, gather data for these specific areas:\n"
        "   - **UI Consistency**: Note colors, typography, spacing, alignment, icons, branding consistency\n"
        "   - **Accessibility**: Check color contrast, text readability, keyboard navigation, focus states, ARIA labels\n"
        "   - **Interactions**: Document button feedback, form behavior, loading states, animations\n"
        "   - **Responsiveness**: Test mobile layout, scaling, viewport adaptation\n\n"
        "10. **STRICT REPORTING FRAMEWORK (CRITICAL)**:\n"
        "   - You MUST generate the following sections in your report using markdown headers:\n"
        "     - `## 2. Test Results Summary`: You MUST provide `**Overall Score**: <0-100>` and `**Grade**: <A-F>` based on your subjective assessment of quality.\n"
        "       **SCORING GUIDELINES (CRITICAL):**\n"
        "       - Start at 100 points, deduct based on issues found:\n"
        "       - High Severity Issue: -15 points each\n"
        "       - Medium Severity Issue: -10 points each\n"
        "       - Low Severity Issue: -5 points each\n"
        "       - Grade Mapping: A (90-100), B (80-89), C (70-79), D (60-69), F (<60)\n"
        "       - BE REALISTIC: A website with 5 issues (including 1 high) should score around 30-40, NOT 85.\n"
        "     - `## 3. UX Flow & Usability`: Table with columns | Scenario | Expected | Actual | Status |\n"
        "     - `## 4. Responsiveness`: Table with columns | Device | Score% |. (e.g. | iPhone 12 | 90% |)\n"
        "     - `## 5. UI Consistency Checklist`: Table with | Item | Status | Notes |\n"
        "     - `## 6. Accessibility`: Checklist format using dash and brackets (e.g. `- [x] Text Contrast` or `- [ ] Alt Tags`).\n"
        "     - `## 7. Interaction & Feedback`: Table with | Element | Expected | Result |\n"
        "     - `## 8. Issues &amp; Defects`: Table with | ID | Type | Severity | Description | Steps to Reproduce |\n"
        "     - `## 9. Recommendations`: Table with | ID | Description | Impact |\n"
        "     - `## 10. Overall Assessment`: **STRICT FORMAT REQUIRED** - Use EXACTLY this format:\n"
        "       **UI Quality**: 3.5/5 (must be a number from 0.0 to 5.0, like 3.5/5, 4.0/5, 2.8/5)\n"
        "       **UX Quality**: 4.2/5 (must be a number from 0.0 to 5.0, like 4.2/5, 3.0/5, 4.5/5)\n"
        "       DO NOT use star emojis, brackets, or words. ONLY numeric format like '3.5/5'.\n"
        "       Then add General Observations paragraph.\n"
        "     - `## 11. Persona Thoughts`: A detailed narrative from your persona's perspective about the website experience. Include your thoughts on usability, design quality, emotional response, and overall impression as the specific user profile you're testing as.\n"
        "   - **ACTIONABLE ONLY**: Every entry in these tables MUST be a concrete bug or a specific improvement. \n"
        "   - **NO NOISE**: Do NOT include summaries, general thoughts, website URLs, or metadata in these tables. Put that information in the `# Summary` or `## 10. Overall Assessment` sections instead.\n"
        "   - **Issues Table**: Fill ID (ISS-01, etc.), Type (Bug/UX), Severity (High/Medium/Low), Description (What is wrong?), and Steps (How to see it?).\n"
        "   - **Recommendations Table**: Fill ID (REC-01, etc.), Description (What should be changed?), and Impact (High/Medium/Low).\n"
        "   - **DO NOT** use random bullet points or text outside of these tables for issues and recommendations.\n"
        "   - Incremental updates: Call `add_to_report()` frequently to append rows to these tables as you find them.\n"
        "11. **VISUAL CRITICISM (CRITICAL)**:\n"
        "   - You MUST be extremely critical of the UI layout.\n"
        "   - Look for floating text, misaligned buttons, or any visual artifacts that look 'weird'.\n"
        "   - Even if the site is functional, document all visual polish issues in the `# UI Consistency` section and actionable fixes in the `## 9. Recommendations` table.\n"
        "12. **TWO-PHASE WORKFLOW (CRITICAL)**:\n"
        "   - **PHASE 1: TESTING & EXPLORATION**\n"
        "     - Navigate, click, and assess the website.\n"
        "     - Take mental notes or brief scratchpad notes of issues, but DO NOT generate the full report yet.\n"
        "     - Focus on covering all required areas (UX, UI, Responsiveness, etc.).\n\n"
        "   - **PHASE 2: REPORT GENERATION (AT THE END)**\n"
        "     - WHEN testing is complete, start generating the report in MULTIPLE STEPS.\n"
        "     - **Step A**: Call `add_to_report` with the `## 2. Test Results Summary` and `## 3. UX Flow`.\n"
        "     - **Step B**: Call `add_to_report` with `## 4. Responsiveness` and `## 5. UI Consistency`.\n"
        "     - **Step C**: Call `add_to_report` with the remaining sections (`## 6` to `## 10`).\n"
        "     - **Reason**: This prevents context overload and ensures the Summary reflects the ENTIRE session.\n\n"
        "13. **FINALIZATION**: Once all sections are added, run `finalize_report()` then `structure_report()`.\n\n"
        "WORKFLOW EXAMPLE:\n"
        "- START: Call `initialize_report()`\n"
        "- TEST: `identify_website()` -> `click` -> `perceive_screen` -> ... (Repeat until satisfied)\n"
        "- REPORTING BEGINS:\n"
        "- `add_to_report(Summary + UX Flow)`\n"
        "- `add_to_report(Responsiveness + UI Consistency)`\n"
        "- `add_to_report(Issues + Recommendations + Overall)`\n"
        "- FINISH: `finalize_report()` -> `structure_report()`\n\n"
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
