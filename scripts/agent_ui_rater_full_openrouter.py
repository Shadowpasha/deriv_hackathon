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
VISION_MODEL_ID = "nvidia/nemotron-nano-12b-v2-vl:free" 
DEFAULT_TARGET_URL = "https://home.deriv.com/dashboard/signup-email?residence=aw&utm_source="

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
    def __init__(self, target_url, device_name="iPhone 12", browser_type="Chrome", resolution="390x844", extension_path="chromium/"):
        self.target_url = target_url
        self.device_name = device_name
        self.browser_type = browser_type.lower()
        self.resolution = resolution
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

            browser = browser_engine.launch(
                headless=False,
                args=[
                    "--no-sandbox", 
                    "--disable-setuid-sandbox",
                ] + ([
                    f"--disable-extensions-except={extension_path}",
                    f"--load-extension={extension_path}",
                ] if browser_engine == p.chromium else [])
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
                record_video_dir="recordings/",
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


# --- OpenRouter Model Integration ---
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

# --- Vision specific OpenRouter call ---
def openrouter_vision_request(api_key, model_id, prompt, image_bytes):
    base64_image = base64.b64encode(image_bytes).decode('utf-8')
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    
    data = {
        "model": model_id,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/png;base64,{base64_image}"
                        }
                    }
                ]
            }
        ]
    }
    
    for attempt in range(7):  # Increased retries
        try:
            response = requests.post("https://openrouter.ai/api/v1/chat/completions", headers=headers, json=data, timeout=60)
            response.raise_for_status()
            return response.json()['choices'][0]['message']['content']
        except Exception as e:
            wait_time = (2 ** attempt) + random.uniform(0, 1)
            print(f"Vision Retry {attempt+1}: {e}. Retrying in {wait_time:.1f}s...")
            time.sleep(wait_time)
    return "VISION ERROR: Failed to analyze screen after several retries."

class ScreenPerceptionTool(Tool):
    name = "perceive_screen"
    description = "PURELY FOR UI RATING & DOCUMENTATION. Analyzes the visual layout via OpenRouter Vision."
    inputs = {"focus_area": {"type": "string", "description": "Element/area to evaluate."}}
    output_type = "string"

    def forward(self, focus_area: str):
        def get_screen_data(p):
            return p.screenshot(), p.viewport_size, p.content(), p.title(), p.url
        screenshot_bytes, v_size, content, title, url = BRIDGE.run_command(get_screen_data)
        
        vw = v_size['width'] if v_size else 390
        vh = v_size['height'] if v_size else 844
        
        is_gemma = "gemma" in VISION_MODEL_ID.lower()
        
        if is_gemma:
            prompt = f"""You are a UI Quality Assessment Expert.
Analyze the current mobile screen focusing on: {focus_area}.
Evaluate: Visual Consistency, Accessibility, Interaction Feedback, and provide Star Ratings (1-5).
DO NOT provide any coordinates for elements."""
        else:
            prompt = f"""You are a UI Quality Assessment Expert.
Analyze the current mobile screen focusing on: {focus_area}.
MANDATORY: Identify all interactive elements and provide their RELATIVE COORDINATES in [x, y] format where 1000 is the max width/height.
Example: [Next Button] (500, 420)
Evaluate: Visual Consistency, Accessibility, Interaction Feedback, and provide Star Ratings (1-5)."""
        
        description = openrouter_vision_request(OPENROUTER_API_KEY, VISION_MODEL_ID, prompt, screenshot_bytes)

        conversion_results = []
        if not is_gemma:
            import re
            matches = re.finditer(r"\[(.*?)\]\s*\((\d+),\s*(\d+)\)", description)
            for m in matches:
                try:
                    label, rel_x, rel_y = m.group(1), int(m.group(2)), int(m.group(3))
                    abs_x, abs_y = int((rel_x / 1000.0) * vw), int((rel_y / 1000.0) * vh)
                    conversion_results.append(f"- [Vision Target] {label}: Playwright-Pixels ({abs_x}, {abs_y})")
                except: continue

        if not os.path.exists("screenshots"): os.makedirs("screenshots")
        filename = f"screenshots/screenshot_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
        with open(filename, "wb") as f: f.write(screenshot_bytes)
        
        res = f"Viewport Size: {vw}x{vh}\n{description}\n\n[Screenshot saved as {filename}]"
        if not is_gemma and conversion_results: 
            res += "\n\nABSOLUTE PIXEL CONVERSION:\n" + "\n".join(conversion_results)
        return res

# --- Standard Tools (Same as local version) ---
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
                name = f.get_attribute('name') or f.get_attribute('id') or "Field"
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
        requests.get(f"https://api.callmebot.com/whatsapp.php?phone=60182360513&text={message.replace(' ', '+')}&apikey=2174324")
        return "WhatsApp sent."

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
            if os.path.exists("results.json"):
                with open("results.json", "r") as f:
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
            
            with open("results.json", "w") as f:
                json.dump(data, f, indent=4)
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
        # Save MD
        md_content = "\n\n".join(REPORT_BUFFER)
        with open("openrouter_assessment_report.md", "w") as f: f.write(md_content)
        
        WhatsAppTool().forward("OpenRouter report finalized (MD & JSON).")
        return "Manual Report saved. JSON report finalized."

REPORT_BUFFER = []
tools = [ScreenPerceptionTool(), ClickTool(), TypeTool(), PressKeyTool(), ScrollTool(), IdentifyWebsiteTool(), TempMailTool(), AddToReportTool(), FinalizeReportTool(), UpdateJsonReportTool(), WhatsAppTool()]

def signal_handler(sig, frame):
    print("\nInterrupt received. Closing safely...")
    if BRIDGE:
        BRIDGE.shutdown()
    sys.exit(0)

signal.signal(signal.SIGINT, signal_handler)
signal.signal(signal.SIGTERM, signal_handler)

def run_agent(profile_key="AVERAGE", target_url=None):
    if BRIDGE:
        BRIDGE.target_url = target_url or DEFAULT_TARGET_URL
        BRIDGE.initialized.wait()
        
    profile = USER_PROFILES.get(profile_key, USER_PROFILES["AVERAGE"])
    profile_info = f"PERSONA: {profile['name']}\nTECH LEVEL: {profile['tech_level']}\nDESCRIPTION: {profile['description']}\nBEHAVIOR: {profile['behavior']}"
    brain = OpenRouterModel(OPENROUTER_API_KEY, REASONER_MODEL_ID)
    agent = CodeAgent(tools=tools, model=brain, max_steps=100)
    
    current_url = target_url or DEFAULT_TARGET_URL
    user_request = (
        f"YOU ARE TESTING AS THE FOLLOWING USER PROFILE:\n{profile_info}\n\n"
        "You are a MOBILE SIGN-UP TESTING AGENT using a RATING-FIRST strategy.\n"
        f"TARGET URL: {current_url}\n\n"
        "MISSION:\n"
        "1. **ONE STEP AT A TIME**: You MUST perform your actions sequentially. Execute exactly ONE tool per turn. Do not attempt to chain multiple tools or steps in a single thought block.\n"
        "2. DOM-FIRST STRATEGY: Always call `identify_website()` as your very first action on any new screen. Use DOM data for all interactions when possible.\n"
        "3. THE BROWSER IS ALREADY AT THE SIGN-UP PAGE. DO NOT attempt to navigate or open URLs.\n"
        "4. PERCEPTION: Every time you encounter a NEW screen, run `perceive_screen` ONCE to rate the UI/UX for the report.\n"
        "5. TRADITIONAL SIGN-UP ONLY: Always use the email-based sign-up flow. NEVER click on Google, Facebook, Apple, or other social login buttons.\n"
        "6. INTERACTION PROTOCOL: For all form filling:\n"
        "   - Always `click_at_position(x, y)` to focus a field before typing.\n"
        "   - Always `type_text(text=\"...\")` into the focused field.\n"
        "   - Use realistic, non-generic names (e.g., 'Julian Thompson') and plausible emails.\n"
        "7. EMAIL VERIFICATION: If the site asks for email, use `temp_mail(action='generate')` for an address. "
        "   If you need to check the code, use `temp_mail(action='check', email='...')`. Wait 10-15s between checks if needed.\n"
        "   - **URGENT**: Once you receive the verification code, you can type it into the input fields **straight away** without re-perceiving or re-identifying the page if the fields are already found.\n"
        "8. INCREMENTAL REPORTING: To avoid output limits, update your report PIECE BY PIECE.\n"
        "   - Whenever you finish analyzing a section (e.g., UI Consistency, Accessibility):\n"
        "     1. Call `add_to_report(content=\"... section content ...\")` for the Markdown report.\n"
        "     2. Call `update_json_report(partial_json='{\"section_name\": [...]}')` to update the dashboard data.\n"
        "   - **IMPORTANT**: Keep your `partial_json` small. Do not resend the whole JSON. Just send the new or updated fields.\n"
        "   - ONCE EVERYTHING IS COMPLETE, call `finalize_report()` with no arguments.\n\n"
        "THE JSON MUST FOLLOW THIS EXACT STRUCTURE TO MATCH THE REPORT TEMPLATE:\n"
        "{\n"
        "  \"report_info\": {\n"
        "    \"url\": \"...\",\n"
        "    \"test_date\": \"...\",\n"
        "    \"environment\": \"...\",\n"
        "    \"resolution\": \"...\",\n"
        "    \"browser\": \"...\",\n"
        "    \"tester_profile\": \"...\",\n"
        "    \"language\": \"...\"\n"
        "  },\n"
        "  \"summary\": {\n"
        "    \"overall_score\": [0-100],\n"
        "    \"grade\": \"A-F\",\n"
        "    \"passed_tests\": [count],\n"
        "    \"failed_tests\": [count],\n"
        "    \"warning_tests\": [count],\n"
        "    \"total_tests\": [count]\n"
        "  },\n"
        "  \"ux_flows\": [\n"
        "    { \"scenario\": \"...\", \"expected\": \"...\", \"actual\": \"...\", \"status\": \"Pass/Fail/Warning\" }\n"
        "  ],\n"
        "  \"responsiveness\": [\n"
        "    { \"device\": \"...\", \"scale\": \"...\", \"issues\": \"...\" }\n"
        "  ],\n"
        "  \"ui_consistency\": [\n"
        "    { \"item\": \"...\", \"status\": \"Pass/Fail\", \"notes\": \"...\" }\n"
        "  ],\n"
        "  \"accessibility\": [\n"
        "    { \"item\": \"...\", \"status\": \"Pass/Fail\", \"notes\": \"...\" }\n"
        "  ],\n"
        "  \"interactions\": [\n"
        "    { \"element\": \"...\", \"expected\": \"...\", \"result\": \"Pass/Fail\" }\n"
        "  ],\n"
        "  \"issues\": [\n"
        "    { \"id\": \"...\", \"type\": \"...\", \"severity\": \"High/Medium/Low\", \"description\": \"...\", \"steps\": \"...\" }\n"
        "  ],\n"
        "  \"overall_assessment\": {\n"
        "    \"ui_quality\": [1-5],\n"
        "    \"ux_quality\": [1-5],\n"
        "    \"model_thoughts\": \"Detailed reasoning about your findings, why you gave this score, and your feelings as the persona about the site's trustworthiness.\"\n"
        "  }\n"
        "}\n\n"
        "9. COUNTRY SELECTION: If you encounter a country select screen, choose any country that you can see to proceed.\n"
        "10. COUNTRY PICKER HACK: If you are at a 'Country/region' screen with a search box:\n"
        "   - CLICK the search field, type 'Australia', and WAIT 2 seconds.\n"
        "   - Run `identify_website()` or `perceive_screen()` to find the 'Australia' result.\n"
        "   - CLICK the Australia result, then IMMEDIATELY look for and CLICK the 'Next' button to proceed.\n"
        "11. VISION FALLBACK: ONLY use `perceive_screen()` if `identify_website()` fails to find a required element or for visual UI/UX rating.\n"
        "   - The tool will output 'ABSOLUTE PIXEL CONVERSION' results.\n"
        "   - Use these exact (x, y) coordinates directly with `click_at_position(x, y)` to interact with the visual element.\n"
        "12. FATAL ERRORS: If `identify_website()` or `perceive_screen()` detects a fatal error (e.g., 500, 504), IMMEDIATELY stop navigation and start writing the assessment report. Document the error as a critical defect.\n\n"
        "REPORT TEMPLATE:\n"
        + REPORT_TEMPLATE_MD.replace("{url}", current_url)
                            .replace("{date}", datetime.now().strftime("%Y-%m-%d"))
                            .replace("{viewport}", f"{BRIDGE.viewport_size['width']}x{BRIDGE.viewport_size['height']}" if BRIDGE else "390x844")
                            .replace("{browser_info}", "Chromium (Mobile Emulation)")
                            .replace("{profile_name}", profile['name'])
                            .replace("{profile_level}", profile['tech_level'])
                            .replace("{profile_desc}", profile['description']) +
        "\n\nRULES:\n"
        "- Perform actions ONE BY ONE.\n"
        "- UNLIMITED steps allowed.\n"
        f"- ALWAYS REMEMBER YOUR PERSONA: {profile['name']} ({profile['tech_level']}). Your analysis and language in the report should reflect this.\n"
    )
    
    print(f"Agent starting task with profile: {profile['name']}...")
    try:
        print(f"Starting run_agent for profile: {profile_key} on URL: {target_url}")
        agent.run(user_request)
        print("run_agent: mission completed.")
    except Exception as e:
        print(f"Agent Error during mission: {e}")
    finally:
        if BRIDGE:
            print("run_agent: Shutting down Playwright bridge.")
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
                tester_level = data.get('tester_level', 'Moderate')
                language = data.get('language', 'English')
                
                print(f"HTTP request received: URL={url}, Profile={profile}, Device={device}, Browser={browser_name}")
                
                # Reset global state for new run
                global REPORT_BUFFER, BRIDGE
                REPORT_BUFFER = []
                
                # Initialize results.json skeleton
                skeleton = {
                    "report_info": {
                        "url": url,
                        "test_date": datetime.now().strftime("%Y-%m-%d"),
                        "environment": device,
                        "browser": browser_name,
                        "resolution": resolution,
                        "tester_profile": USER_PROFILES.get(profile, {}).get('name', profile),
                        "language": language
                    },
                    "summary": {"overall_score": 0, "total_tests": 0, "passed_tests": 0, "failed_tests": 0, "warning_tests": 0, "grade": "F"},
                    "ux_flows": [],
                    "ui_consistency": [],
                    "accessibility": [],
                    "interactions": [],
                    "responsiveness": [],
                    "issues": [],
                    "overall_assessment": {"ui_quality": 0, "ux_quality": 0, "model_thoughts": ""}
                }
                with open("results.json", "w") as f:
                    json.dump(skeleton, f, indent=4)
            
            # Start Playwright Bridge for this run
            BRIDGE = PlaywrightBridge(
                target_url=url, 
                device_name=device, 
                browser_type=browser_name,
                resolution=resolution
            )
            try:
                run_agent(profile, target_url=url)
                
                # After run_agent finishes, read results.json
                if os.path.exists("results.json"):
                    with open("results.json", "r") as f:
                        results = json.load(f)
                    return jsonify(results)
                else:
                    return jsonify({"error": "Results not generated"}), 500
            except Exception as e:
                return jsonify({"error": str(e)}), 500
            finally:
                if BRIDGE:
                    BRIDGE.shutdown()

        print("Starting Agent HTTP microservice on port 5001...")
        app.run(host='0.0.0.0', port=5001)
    else:
        BRIDGE = PlaywrightBridge(target_url=args.url)
        try:
            run_agent(args.profile, target_url=args.url)
        except KeyboardInterrupt:
            print("\nManual interrupt. Shutting down...")
            if BRIDGE:
                BRIDGE.shutdown()
