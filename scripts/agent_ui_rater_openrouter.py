import os
import torch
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
from bs4 import BeautifulSoup
from transformers import AutoProcessor, AutoModelForImageTextToText, BitsAndBytesConfig
from smolagents import CodeAgent, Tool, Model
from smolagents.models import ChatMessage, MessageRole
from playwright.sync_api import sync_playwright

# --- Screenshot/Image Safety ---
from PIL import ImageFile
ImageFile.LOAD_TRUNCATED_IMAGES = True

# --- Configuration ---
MODEL_ID = "ByteDance-Seed/UI-TARS-2B-SFT"  
OPENROUTER_API_KEY = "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"
REASONER_MODEL_ID = "openrouter/pony-alpha"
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
    """Centralizes Playwright operations in a single background thread to avoid greenlet errors."""
    def __init__(self, target_url=None):
        self.cmd_queue = queue.Queue()
        self.target_url = target_url or DEFAULT_TARGET_URL
        self.thread = threading.Thread(target=self._run_loop, daemon=True)
        self.thread.start()
        self.initialized = threading.Event()

    def _run_loop(self):
        with sync_playwright() as p:
            extension_path = os.path.abspath("./chromium")
            print(f"Initializing Playwright Bridge in background thread... Extension path: {extension_path}")
            browser = p.chromium.launch(
                    headless=False,
                    args=[
                        "--no-sandbox", 
                        "--disable-setuid-sandbox",
                        f"--disable-extensions-except={extension_path}",
                        f"--load-extension={extension_path}",
                    ]
                )
            # Emulate iPhone 12
            context = browser.new_context(
                **p.devices['iPhone 12'],
                record_video_dir="recordings/",
            )
            page = context.new_page()
            
            print(f"Navigating to {self.target_url}...")
            page.goto(self.target_url)
            page.wait_for_load_state("networkidle")
            time.sleep(3)
            
            self.page = page
            self.context = context
            self.browser = browser
            self.playwright = p
            
            # Get internal viewport size for scaling
            self.viewport_size = page.viewport_size or {"width": 390, "height": 844}
            self.initialized.set()

            while True:
                cmd_func, args, kwargs, result_queue = self.cmd_queue.get()
                if cmd_func is None: # Shutdown signal
                    break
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
        if not success:
            raise Exception(f"Playwright Task Error: {result}")
        return result

    def shutdown(self):
        self.cmd_queue.put((None, None, None, None))
        self.thread.join(timeout=5)

# Global bridge instance
BRIDGE = None

# --- Standardized Report Template ---
REPORT_TEMPLATE_MD = """
# UI Assessment Report

## 1. Report Information
- **URL**: {url}
- **Test Date**: {date}
- **Environment**: Mobile (iPhone 12 Emulation)
- **Resolution**: 390x844
- [ ] Browser:  Chromium
- **Tester Profile**: {profile_name} ({profile_level})
- **Tester Persona**: {profile_desc}

## 2. Test Scope
- [ ] Layout & visual consistency
- [ ] Responsiveness
- [ ] Accessibility
- [ ] Navigation & user flow
- [ ] Micro-interactions & animations
- [ ] Error states & empty states

## 3. UI Consistency Checklist
| Item | Status | Notes |
|------|--------|-------|
| Color usage matches design | Pass/Fail | |
| Typography consistent | Pass/Fail | |
| Spacing & alignment correct | Pass/Fail | |
| Icons & imagery consistent | Pass/Fail | |
| Branding applied correctly | Pass/Fail | |
| Custom Requirement | Pass/Fail | |

## 4. UX Flow & Usability
| Scenario | Expected Behavior | Actual Behavior | Status |
|----------|-------------------|-----------------|--------|
| Sign up flow | | | Pass/Fail |
| Login flow | | | Pass/Fail |
| Custom flow | | | Pass/Fail |

## 5. Responsiveness & Layout
| Screen Size / Device | Result | Issues Found |
|----------------------|--------|--------------|
| Mobile | Pass/Fail | |
| Tablet | Pass/Fail | |
| Desktop | Pass/Fail | |

## 6. Accessibility
- [ ] Color contrast acceptable
- [ ] Text readable at 200% zoom
- [ ] Keyboard navigation works
- [ ] Focus states visible
- [ ] Screen reader labels present

## 7. Interaction & Feedback
| Element | Expected Feedback | Result |
|---------|-------------------|--------|
| Buttons | Hover / Active / Disabled states | Pass/Fail |
| Forms | Validation & error messaging | Pass/Fail |
| Loaders | Clear loading indicators | Pass/Fail |
| Animations | Smooth & meaningful | Pass/Fail |

## 8. Issues & Defects
| ID | Type | Severity | Description | Steps to Reproduce | Screenshot |
|----|------|----------|-------------|--------------------|------------|
| UX-01 | UI / UX | Low / Med / High | | | |

## 9. Overall Assessment
- **UI Quality**: ☆☆☆☆☆
- **UX Quality**: ☆☆☆☆☆

## 10. General UX Observations
- 

## 11. Summary Findings
- 

## 12. Recommendations
- 
"""

# --- Threading Lock for Safety ---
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
    bnb_4bit_compute_dtype=torch.bfloat16,
    bnb_4bit_use_double_quant=True,
    bnb_4bit_quant_type="nf4",
    llm_int8_enable_fp32_cpu_offload=True,
)

model = AutoModelForImageTextToText.from_pretrained(
    MODEL_ID,
    trust_remote_code=True,
    quantization_config=quantization_config,
    device_map="auto"
)

# --- OpenRouter Model for Agent Reasoning ---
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
        
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }
        
        data = {
            "model": self.model_id,
            "messages": formatted_messages,
            "max_tokens": kwargs.get("max_new_tokens", 1024)
        }
        
        max_retries = 10
        backoff_factor = 2
        for attempt in range(max_retries):
            try:
                response = requests.post(self.url, headers=headers, data=json.dumps(data))
                response.raise_for_status()
                result = response.json()
                content = result['choices'][0]['message']['content']
                if attempt > 0:
                    print(f"Successfully recovered after {attempt} retries.")
                return ChatMessage(role=MessageRole.ASSISTANT, content=content)
            except Exception as e:
                status_code = getattr(e.response, 'status_code', 0) if hasattr(e, 'response') else 0
                if status_code in [429, 500, 502, 503, 504] or status_code == 0:
                    wait_time = (backoff_factor ** attempt) + random.uniform(0, 1)
                    print(f"Server error or Rate Limit ({status_code}). Retrying in {wait_time:.1f}s... (Attempt {attempt+1}/{max_retries})")
                    time.sleep(wait_time)
                    continue
                raise e
        
        raise Exception("Failed to get response after multiple retries.")
brain_model = OpenRouterModel(api_key=OPENROUTER_API_KEY, model_id=REASONER_MODEL_ID)

# --- Playwright-based Tools ---

class ScreenPerceptionTool(Tool):
    name = "perceive_screen"
    description = "PURELY FOR UI RATING & DOCUMENTATION. Analyzes the visual layout for the report."
    inputs = {
        "focus_area": {"type": "string", "description": "Element/area to evaluate (e.g., 'consistency', 'accessibility')."}
    }
    output_type = "string"

    def forward(self, focus_area: str):
        # Capture screenshot and CURRENT viewport size from the bridge thread
        def get_screen_data(p):
            return p.screenshot(), p.viewport_size, p.content(), p.title(), p.url
            
        screenshot_bytes, v_size, content, title, url = BRIDGE.run_command(get_screen_data)
        image = Image.open(BytesIO(screenshot_bytes))

        # Fatal Error Detection
        error_patterns = ["504 Gateway Time-out", "504 Gateway Timeout", "502 Bad Gateway", "500 Internal Server Error", "404 Not Found"]
        detected_error = None
        for pattern in error_patterns:
            if pattern.lower() in title.lower() or pattern.lower() in content.lower():
                detected_error = pattern
                break
        
        if detected_error:
            error_msg = f"FATAL WEBSITE ERROR DETECTED: {detected_error} on {url}. Starting report writing..."
            WhatsAppTool().forward(error_msg)
            return f"Viewport Size: {v_size['width']}x{v_size['height']}\n!!! FATAL ERROR DETECTED: {error_msg} !!!\nProceed to report writing immediately."
        
        # Use fallback if v_size is None
        vw = v_size['width'] if v_size else 390
        vh = v_size['height'] if v_size else 844
        
        prompt = f"""You are a UI Quality Assessment Expert and Vision Interaction Assistant.
TASK:
1. Generate an EVALUATIVE report on the current screen ({focus_area}).
2. MANDATORY: IDENTIFY ALL interactive elements (buttons, inputs, specific list items, dropdown options) and provide their RELATIVE COORDINATES in [x, y] format where 1000 is the maximum width/height.
   - YOU MUST PROVIDE COORDINATES for every clickable element you see. This is NOT optional.

## Metrics to Evaluate
1. Visual Consistency (Colors, Fonts, Alignment)
2. Accessibility (Contrast, Readability)
3. Interaction Feedback (Does the UI look responsive?)
4. Star Ratings (1-5) for UI and UX

## Output Format for Coordinates (MANDATORY):
At the end of your analysis, provide a list of ALL interactive elements.
Format: [Element Name] (x_relative, y_relative)
Example: [Next Button] (500, 420)
"""
        
        messages = [{"role": "user", "content": [
            {"type": "image", "image": image},
            {"type": "text", "text": prompt}
        ]}]

        text = processor.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
        inputs = processor(text=[text], images=[image], return_tensors="pt").to(model.device)

        with torch.no_grad():
            output_ids = model.generate(**inputs, max_new_tokens=500)
        
        description = processor.decode(output_ids[0][len(inputs.input_ids[0]):], skip_special_tokens=True).strip()

        # --- Coordinate Conversion Logic ---
        import re
        # Find matches of "[Name] (x, y)"
        matches = re.finditer(r"\[(.*?)\]\s*\((\d+),\s*(\d+)\)", description)
        
        conversion_results = []
        for m in matches:
            label = m.group(1)
            try:
                rel_x = int(m.group(2))
                rel_y = int(m.group(3))
                
                # UI-TARS uses 0-1000 scale. Playwright uses exact CSS pixels.
                abs_x = int((rel_x / 1000.0) * vw)
                abs_y = int((rel_y / 1000.0) * vh)
                
                conversion_results.append(f"- [Vision Target] {label}: Playwright-Pixels ({abs_x}, {abs_y})")
            except ValueError:
                continue

        if not os.path.exists("screenshots"):
            os.makedirs("screenshots")
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"screenshots/screenshot_{timestamp}.png"
        image.save(filename)
        
        final_output = f"Viewport Size: {vw}x{vh}\n{description}\n\n[Screenshot saved as {filename}]"
        if conversion_results:
            final_output += "\n\nABSOLUTE PIXEL CONVERSION (Use these for click_at_position):\n" + "\n".join(conversion_results)
            
        return final_output

class ClickTool(Tool):
    name = "click_at_position"
    description = "Clicks at a specific coordinate using Playwright (no physical mouse movement)."
    inputs = {
        "x": {"type": "integer", "description": "X coordinate"},
        "y": {"type": "integer", "description": "Y coordinate"}
    }
    output_type = "string"

    def forward(self, x: int, y: int):
        # Clicks directly at the provided pixel coordinates
        BRIDGE.run_command(lambda p, ax, ay: p.mouse.click(ax, ay), x, y)
        time.sleep(1)
        return f"Clicked at pixel position ({x}, {y}) via Playwright."


class TypeTool(Tool):
    name = "type_text"
    description = "Types text into the currently focused field."
    inputs = {"text": {"type": "string", "description": "Text to type"}}
    output_type = "string"

    def forward(self, text: str):
        BRIDGE.run_command(lambda p, txt: p.keyboard.type(txt, delay=100), text)
        return f"Typed: {text}"

class PressKeyTool(Tool):
    name = "press_key"
    description = "Presses a keyboard key (e.g., 'Tab', 'Enter', 'F5')."
    inputs = {"key": {"type": "string", "description": "The key to press."}}
    output_type = "string"

    def forward(self, key: str):
        BRIDGE.run_command(lambda p, k: p.keyboard.press(k), key)
        time.sleep(0.5)
        return f"Pressed key: {key}"

class ScrollTool(Tool):
    name = "scroll"
    description = "Scrolls the page."
    inputs = {"direction": {"type": "string", "description": "'up' or 'down'"}}
    output_type = "string"

    def forward(self, direction: str):
        delta = 800 if direction == "down" else -800
        def scroll_with_focus(p, d):
            # Click at a safe corner (bottom right) for focus to avoid accidental button clicks
            vw = BRIDGE.viewport_size['width']
            vh = BRIDGE.viewport_size['height']
            p.mouse.click(vw - 10, vh - 10)
            time.sleep(0.2)
            p.mouse.wheel(0, d)
            
        BRIDGE.run_command(scroll_with_focus, delta)
        time.sleep(1)
        return f"Scrolled {direction} with focus click."

class IdentifyWebsiteTool(Tool):
    name = "identify_website"
    description = "Programmatically analyzes the live DOM to find fields and buttons with their exact coordinates."
    inputs = {}
    output_type = "string"

    def forward(self):
        def extract_info(page):
            # Extract inputs
            inputs_el = page.query_selector_all('input:not([type="radio"]):not([type="checkbox"]), textarea, [role="textbox"]')
            fields = []
            for i in inputs_el[:50]:
                name = i.get_attribute('name') or i.get_attribute('id') or i.get_attribute('placeholder') or 'unnamed'
                box = i.bounding_box()
                coord = f"({int(box['x'] + box['width']/2)}, {int(box['y'] + box['height']/2)})" if box else "Unknown"
                fields.append(f"- [Field] Name: {name}, Pixel-Center: {coord}")

            # Extract Radios/Checkboxes
            choices_el = page.query_selector_all('input[type="radio"], input[type="checkbox"]')
            choices = []
            for c in choices_el[:50]:
                type_name = c.get_attribute('type')
                name = c.get_attribute('name') or c.get_attribute('id') or 'unnamed'
                is_checked = c.is_checked()
                box = c.bounding_box()
                coord = f"({int(box['x'] + box['width']/2)}, {int(box['y'] + box['height']/2)})" if box else "Unknown"
                choices.append(f"- [{type_name.capitalize()}] Name: {name}, Checked: {is_checked}, Pixel-Center: {coord}")

            # Extract Dropdowns
            selects_el = page.query_selector_all('select, [role="combobox"], [role="listbox"]')
            selects = []
            for s in selects_el[:50]:
                name = (s.get_attribute('name') or s.get_attribute('id') or 
                        s.get_attribute('aria-label') or s.get_attribute('placeholder') or 'unnamed')
                tag = s.evaluate("node => node.tagName.toLowerCase()")
                val = s.evaluate("node => node.value") if tag == 'select' else s.inner_text().strip()
                box = s.bounding_box()
                coord = f"({int(box['x'] + box['width']/2)}, {int(box['y'] + box['height']/2)})" if box else "Unknown"
                selects.append(f"- [Dropdown] Name: {name}, Current Value: {val}, Pixel-Center: {coord}")

            # Extract options
            options_el = page.query_selector_all('[role="option"], [role="menuitem"], [role="treeitem"], li, .country-item, [class*="item"]')
            options = []
            for o in options_el[:60]:
                text = o.inner_text().strip()
                if text and o.is_visible():
                    box = o.bounding_box()
                    if box and box['width'] > 0 and box['height'] > 0:
                        coord = f"({int(box['x'] + box['width']/2)}, {int(box['y'] + box['height']/2)})"
                        options.append(f"- [Option] Text: {text[:40]}, Pixel-Center: {coord}")

            # Extract buttons
            buttons_el = page.query_selector_all('button, [role="button"], a, [onclick], [role="link"]')
            btns = []
            for b in buttons_el[:50]:
                text = (b.inner_text() or b.get_attribute('aria-label') or 
                        b.get_attribute('title') or b.get_attribute('placeholder') or 'Interactive').strip()
                if not text: continue
                box = b.bounding_box()
                if not box or box['width'] < 1 or box['height'] < 1: continue
                coord = f"({int(box['x'] + box['width']/2)}, {int(box['y'] + box['height']/2)})"
                btns.append(f"- [Clickable] Text: {text[:40]}, Pixel-Center: {coord}")

            # Extract visible text
            text_el = page.query_selector_all('h1, h2, h3, h4, p, label, strong, em')
            visible_text = [t.inner_text().strip() for t in text_el if t.inner_text().strip() and t.is_visible()]

            res = "Playwright Live DOM Analysis:\n"
            
            # Fatal Error Detection
            page_content = page.content()
            page_title = page.title()
            error_patterns = ["504 Gateway Time-out", "504 Gateway Timeout", "502 Bad Gateway", "500 Internal Server Error", "404 Not Found"]
            
            detected_error = None
            for pattern in error_patterns:
                if pattern.lower() in page_title.lower() or pattern.lower() in page_content.lower():
                    detected_error = pattern
                    break
            
            if detected_error:
                error_msg = f"FATAL WEBSITE ERROR DETECTED: {detected_error} on {page.url}. Starting report writing..."
                WhatsAppTool().forward(error_msg)
                res += f"!!! ALERT: {error_msg} !!!\n"

            if fields: res += "Text Fields:\n" + "\n".join(fields) + "\n"
            if choices: res += "Selection (Radio/Checkbox):\n" + "\n".join(choices) + "\n"
            if selects: res += "Dropdowns:\n" + "\n".join(selects) + "\n"
            if options: res += "Interactive Options:\n" + "\n".join(options) + "\n"
            if btns: res += "Buttons & Links:\n" + "\n".join(btns) + "\n"
            if visible_text: res += "\nVisible Page Text:\n- " + "\n- ".join(visible_text[:30])
            
            return res

        return BRIDGE.run_command(extract_info)


# --- Global Session State for Temp Mail ---
TEMP_MAIL_SESSION = {
    "email": None,
    "password": None,
    "token": None
}

REPORT_BUFFER = []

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
                
                return f"Generated email: {address} (Session active)"

            elif action == "check":
                if email and TEMP_MAIL_SESSION["email"] != email:
                    return f"Error: The requested email {email} does not match the current session ({TEMP_MAIL_SESSION['email']})."

                if not TEMP_MAIL_SESSION["token"]:
                    return "Error: No active email session. Generate an email first."
                
                headers = {"Authorization": f"Bearer {TEMP_MAIL_SESSION['token']}"}
                
                try:
                    msg_list_resp = requests.get("https://api.mail.tm/messages", headers=headers, timeout=10)
                    msg_list_resp.raise_for_status()
                except requests.exceptions.HTTPError as he:
                    if he.response.status_code == 401 and TEMP_MAIL_SESSION["email"] and TEMP_MAIL_SESSION["password"]:
                        new_token = login(TEMP_MAIL_SESSION["email"], TEMP_MAIL_SESSION["password"])
                        headers["Authorization"] = f"Bearer {new_token}"
                        msg_list_resp = requests.get("https://api.mail.tm/messages", headers=headers, timeout=10)
                        msg_list_resp.raise_for_status()
                    else:
                        raise he

                messages = msg_list_resp.json()['hydra:member']
                if not messages:
                    return "Inbox is empty."
                
                msg_id = messages[0]['id']
                msg_detail_resp = requests.get(f"https://api.mail.tm/messages/{msg_id}", headers=headers, timeout=10)
                msg_detail_resp.raise_for_status()
                msg_data = msg_detail_resp.json()
                
                return f"From: {msg_data['from']['address']}\nSubject: {msg_data['subject']}\nContent: {msg_data['text']}"
            
            return "Invalid action. Use 'generate' or 'check'."
        except Exception as e:
            return f"Mail.tm Error: {str(e)}. Please try again."

class WhatsAppTool(Tool):
    name = "send_whatsapp"
    description = "Sends a WhatsApp notification message to the user for status updates or fatal errors."
    inputs = {"message": {"type": "string", "description": "The message to send."}}
    output_type = "string"

    def forward(self, message: str):
        # URL encoding spaces
        encoded_text = message.replace(" ", "+")
        url = f"https://api.callmebot.com/whatsapp.php?phone=60182360513&text={encoded_text}&apikey=2174324"
        try:
            resp = requests.get(url, timeout=10)
            resp.raise_for_status()
            return f"WhatsApp message sent: {message}"
        except Exception as e:
            return f"Failed to send WhatsApp: {str(e)}"

class AddToReportTool(Tool):
    name = "add_to_report"
    description = "Appends a section to the assessment report buffer."
    inputs = {"content": {"type": "string", "description": "Markdown content for a specific section."}}
    output_type = "string"

    def forward(self, content: str):
        global REPORT_BUFFER
        REPORT_BUFFER.append(content)
        return f"Section added. Buffer now has {len(REPORT_BUFFER)} sections."

class FinalizeReportTool(Tool):
    name = "finalize_report"
    description = "Compiles all buffered sections and saves the final assessment report."
    inputs = {}
    output_type = "string"

    def forward(self):
        global REPORT_BUFFER
        if not REPORT_BUFFER:
            return "Error: Report buffer is empty."
        
        final_content = "\n\n".join(REPORT_BUFFER)
        with open("mobile_signup_report.txt", "w") as f:
            f.write(final_content)
        
        REPORT_BUFFER = []

        # Notify via WhatsApp
        WhatsAppTool().forward("UI Assessment Report has been finalized and saved.")
        
        return "Report finalized and saved as mobile_signup_report.txt."

tools = [
    ScreenPerceptionTool(), 
    ClickTool(), 
    TypeTool(), 
    PressKeyTool(), 
    ScrollTool(), 
    IdentifyWebsiteTool(), 
    TempMailTool(),
    AddToReportTool(),
    FinalizeReportTool(),
    WhatsAppTool()
]

brain_model = OpenRouterModel(api_key=OPENROUTER_API_KEY, model_id=REASONER_MODEL_ID)
agent = CodeAgent(tools=tools, model=brain_model, max_steps=100)

def signal_handler(sig, frame):
    print("\nInterrupt received. Closing safely...")
    if BRIDGE:
        BRIDGE.shutdown()
    sys.exit(0)

signal.signal(signal.SIGINT, signal_handler)
signal.signal(signal.SIGTERM, signal_handler)

def run_agent(profile_key="AVERAGE"):
    profile = USER_PROFILES.get(profile_key, USER_PROFILES["AVERAGE"])
    profile_info = f"PERSONA: {profile['name']}\nTECH LEVEL: {profile['tech_level']}\nDESCRIPTION: {profile['description']}\nBEHAVIOR: {profile['behavior']}"
    
    user_request = (
        f"YOU ARE TESTING AS THE FOLLOWING USER PROFILE:\n{profile_info}\n\n"
        "You are a MOBILE SIGN-UP TESTING AGENT using a RATING-FIRST strategy.\n"
        f"TARGET URL: {DEFAULT_TARGET_URL}\n\n"
        "MISSION:\n"
        "1. DOM-FIRST STRATEGY: Always call `identify_website()` as your very first action on any new screen. Use DOM data for all interactions when possible.\n"
        "2. THE BROWSER IS ALREADY AT THE SIGN-UP PAGE. DO NOT attempt to navigate or open URLs.\n"
        "3. PERCEPTION: Every time you encounter a NEW screen, run `perceive_screen` ONCE to rate the UI/UX for the report.\n"
        "4. TRADITIONAL SIGN-UP ONLY: Always use the email-based sign-up flow. NEVER click on Google, Facebook, Apple, or other social login buttons.\n"
        "5. INTERACTION PROTOCOL: For all form filling:\n"
        "   - Always `click_at_position(x, y)` to focus a field before typing.\n"
        "   - Always `type_text(text=\"...\")` into the focused field.\n"
        "   - Use realistic, non-generic names (e.g., 'Julian Thompson') and plausible emails.\n"
        "6. EMAIL VERIFICATION: If the site asks for email, use `temp_mail(action='generate')` for an address. "
        "   If you need to check the code, use `temp_mail(action='check', email='...')`. Wait 10-15s between checks if needed.\n"
        "7. STABLE INCREMENTAL REPORTING: Build your 12-section report PIECE BY PIECE to avoid syntax errors.\n"
        "   - Whenever you finish analyzing a section (e.g., UI Consistency, Accessibility), call `add_to_report(content=\"... section content ...\")`.\n"
        "   - Fill out all 12 sections of the provided template incrementally.\n"
        "   - ONCE REPORTING IS COMPLETE, call `finalize_report()` to save the file.\n\n"
        "8. COUNTRY SELECTION: If you encounter a country select screen, choose any country that you can see to proceed.\n"
        "9. COUNTRY PICKER HACK: If you are at a 'Country/region' screen with a search box:\n"
        "   - CLICK the search field, type 'Australia', and WAIT 2 seconds.\n"
        "   - Run `identify_website()` or `perceive_screen()` to find the 'Australia' result.\n"
        "   - CLICK the Australia result, then IMMEDIATELY look for and CLICK the 'Next' button to proceed.\n"
        "10. VISION FALLBACK: ONLY use `perceive_screen()` if `identify_website()` fails to find a required element or for visual UI/UX rating.\n"
        "   - The tool will output 'ABSOLUTE PIXEL CONVERSION' results.\n"
        "   - Use these exact (x, y) coordinates directly with `click_at_position(x, y)` to interact with the visual element.\n"
        "11. FATAL ERRORS: If `identify_website()` or `perceive_screen()` detects a fatal error (e.g., 500, 504), IMMEDIATELY stop navigation and start writing the assessment report. Document the error as a critical defect.\n\n"
        "REPORT TEMPLATE:\n"
        + REPORT_TEMPLATE_MD.replace("{url}", DEFAULT_TARGET_URL)
                            .replace("{date}", datetime.now().strftime("%Y-%m-%d"))
                            .replace("{profile_name}", profile['name'])
                            .replace("{profile_level}", profile['tech_level'])
                            .replace("{profile_desc}", profile['description']) +
        "\n\nRULES:\n"
        "- Perform actions ONE BY ONE.\n"
        "- UNLIMITED steps allowed.\n"
        "- PROCEED until completion or an INSURMOUNTABLE roadblock.\n"
        f"- ALWAYS REMEMBER YOUR PERSONA: {profile['name']} ({profile['tech_level']}). Your analysis and language in the report should reflect this.\n"
    )

    print("Agent starting task...")
    try:
        agent.run(user_request)
    except Exception as e:
        print(f"Agent Error: {e}")
    finally:
        global BRIDGE
        if BRIDGE:
            BRIDGE.shutdown()

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Run UI Rater with different user profiles.")
    parser.add_argument("--profile", type=str, choices=list(USER_PROFILES.keys()), default="AVERAGE", help="User profile to simulate.")
    args = parser.parse_args()
    
    print(f"Starting agent with profile: {args.profile}")
    BRIDGE = PlaywrightBridge()
    run_agent(profile_key=args.profile)