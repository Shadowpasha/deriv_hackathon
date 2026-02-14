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
from PIL import ImageFile
from plyer import notification
import cv2
import numpy as np

ImageFile.LOAD_TRUNCATED_IMAGES = True

# OpenAI Configuration
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "your-openai-api-key-here")
VISION_MODEL_ID = "gpt-4o"  # GPT-4o supports vision
REASONER_MODEL_ID = "gpt-4o"  # Same model for reasoning
DEFAULT_TARGET_URL = "https://home.deriv.com/dashboard/signup-email?residence=aw&utm_source="

print("Using OpenAI GPT-4o for both Vision and Reasoning...")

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
            "You expect modern design patterns and will be critical of anything that feels outdated or clunky. "
            "Your report should focus on technical polish and advanced UX patterns."
        ),
        "behavior": "Fast and critical. Notices small details. Expects high-quality design."
    }
}

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
RUNS_DIR = os.path.join(ROOT_DIR, "runs")
if not os.path.exists(RUNS_DIR):
    os.makedirs(RUNS_DIR)

CURRENT_RUN_DIR = None

REPORT_TEMPLATE_MD = """# UI/UX Test Report

## 1. Report Information
**URL**: {url}
**Test Date**: {date}
**Environment**: {device_name}
**Resolution**: {viewport}
**Browser**: {browser_info}
**Tester Profile**: {profile_name} ({profile_level})
**Tester Persona**: {profile_desc}
**Testing Objective**: {mission_goal}
**Language**: {language}

---
"""

class PlaywrightBridge:
    def __init__(self, device_name="iPhone 12", browser_type="chromium", target_url=None):
        self.device_name = device_name
        self.browser_type = browser_type
        self.target_url = target_url or DEFAULT_TARGET_URL
        self.page = None
        self.browser = None
        self.context = None
        self.playwright = None
        self.command_queue = queue.Queue()
        self.result_queue = queue.Queue()
        self.thread = threading.Thread(target=self._run_playwright, daemon=True)
        self.initialized = threading.Event()
        self.thread.start()
        self.initialized.wait()
        self.viewport_size = {"width": 390, "height": 844}

    def _run_playwright(self):
        self.playwright = sync_playwright().start()
        browser_launcher = getattr(self.playwright, self.browser_type)
        self.browser = browser_launcher.launch(headless=False)
        device_config = self.playwright.devices.get(self.device_name, self.playwright.devices["iPhone 12"])
        self.context = self.browser.new_context(**device_config)
        self.page = self.context.new_page()
        self.viewport_size = self.page.viewport_size
        self.page.goto(self.target_url, wait_until="networkidle", timeout=60000)
        self.initialized.set()
        
        while True:
            try:
                cmd, args = self.command_queue.get(timeout=0.1)
                if cmd == "SHUTDOWN":
                    break
                result = cmd(self.page, *args)
                self.result_queue.put(("SUCCESS", result))
            except queue.Empty:
                continue
            except Exception as e:
                self.result_queue.put(("ERROR", str(e)))
        
        self.context.close()
        self.browser.close()
        self.playwright.stop()

    def run_command(self, func, *args):
        self.command_queue.put((func, args))
        status, result = self.result_queue.get()
        if status == "ERROR":
            raise Exception(result)
        return result

    def shutdown(self):
        self.command_queue.put(("SHUTDOWN", ()))
        self.thread.join(timeout=5)

BRIDGE = PlaywrightBridge()

class OpenAIModel(Model):
    """OpenAI Model for reasoning using GPT-4o"""
    def __init__(self, api_key: str, model_id: str):
        self.api_key = api_key
        self.model_id = model_id
        self.url = "https://api.openai.com/v1/chat/completions"
    
    def generate(self, messages, stop_sequences=None, grammar=None, **kwargs):
        formatted_messages = []
        for msg in messages:
            if isinstance(msg, ChatMessage):
                role = "user" if msg.role == MessageRole.USER else "assistant" if msg.role == MessageRole.ASSISTANT else "system"
                formatted_messages.append({"role": role, "content": msg.content})
            elif isinstance(msg, dict):
                formatted_messages.append(msg)
        
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        data = {
            "model": self.model_id, 
            "messages": formatted_messages, 
            "max_tokens": kwargs.get("max_new_tokens", 4096),
        }
        
        for attempt in range(10):
            try:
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
                print(f"OpenAI Error: {error_msg}")
                print(f"Retrying in {wait_time:.1f}s... (Attempt {attempt+1}/10)")
                time.sleep(wait_time)
        raise Exception("Failed to get response from OpenAI.")

def openai_vision_request(prompt, image_bytes):
    """Use OpenAI GPT-4o for vision analysis"""
    try:
        # Encode image to base64
        base64_image = base64.b64encode(image_bytes).decode('utf-8')
        
        headers = {
            "Authorization": f"Bearer {OPENAI_API_KEY}",
            "Content-Type": "application/json"
        }
        
        question = (
            f"Act as a highly critical UI/UX Quality Assurance auditor. Analyze this mobile screen with a 'zero-tolerance' for visual flaws.\n"
            f"Focus specifically on: {prompt}\n\n"
            f"CRITICAL CHECKS:\n"
            f"1. **Floating Elements**: Look for text or icons that seem 'lost' or floating outside of their containers/buttons.\n"
            f"2. **Alignment & Spacing**: Identify any components that are slightly misaligned, overlapping, or have inconsistent padding.\n"
            f"3. **Artifacts**: Point out any 'weird' looking buttons, broken textures, or text that appears where it shouldn't.\n"
            f"4. **Visual Hierarchy**: Note if any important information is being overshadowed by less important elements.\n\n"
            f"Be brutally honest and specific about any visual inconsistencies you find."
        )
        
        payload = {
            "model": VISION_MODEL_ID,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": question
                        },
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/png;base64,{base64_image}"
                            }
                        }
                    ]
                }
            ],
            "max_tokens": 512
        }
        
        response = requests.post("https://api.openai.com/v1/chat/completions", 
                                headers=headers, 
                                json=payload, 
                                timeout=60)
        response.raise_for_status()
        result = response.json()
        content = result['choices'][0]['message']['content']
        return f"Critical Visual Analysis: {content}"
    except Exception as e:
        return f"OPENAI VISION ERROR: {str(e)}"

class ScreenPerceptionTool(Tool):
    name = "perceive_screen"
    description = "PURELY FOR UI RATING & DOCUMENTATION. Analyzes the visual layout via OpenAI GPT-4o Vision."
    inputs = {"focus_area": {"type": "string", "description": "Element/area to evaluate."}}
    output_type = "string"

    def forward(self, focus_area: str):
        def get_screen_data(p):
            return p.screenshot(), p.viewport_size, p.content(), p.title(), p.url
        screenshot_bytes, v_size, content, title, url = BRIDGE.run_command(get_screen_data)
        
        vw = v_size['width'] if v_size else 390
        vh = v_size['height'] if v_size else 844
        
        prompt = f"Analyze the current mobile screen focusing on: {focus_area}."
        description = openai_vision_request(prompt, screenshot_bytes)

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
    description = "Clicks at exact pixel coordinates."
    inputs = {"x": {"type": "integer", "description": "X coordinate"}, "y": {"type": "integer", "description": "Y coordinate"}}
    output_type = "string"
    def forward(self, x: int, y: int):
        def do_click(p, cx, cy):
            p.mouse.click(cx, cy)
            time.sleep(1.5)
            return "Clicked."
        result = BRIDGE.run_command(do_click, x, y)
        
        global SCREENSHOT_LIST
        if SCREENSHOT_LIST:
            SCREENSHOT_LIST[-1]['clicks'].append((x, y))
        
        return f"Clicked at ({x}, {y}). {result}"

class TypeTool(Tool):
    name = "type_text"
    description = "Types text into the currently focused element."
    inputs = {"text": {"type": "string", "description": "Text to type"}}
    output_type = "string"
    def forward(self, text: str):
        def do_type(p, t):
            p.keyboard.type(t, delay=100)
            time.sleep(0.5)
            return "Typed."
        return BRIDGE.run_command(do_type, text)

class PressKeyTool(Tool):
    name = "press_key"
    description = "Presses a keyboard key (e.g., 'Enter', 'Tab', 'Escape')."
    inputs = {"key": {"type": "string", "description": "Key name"}}
    output_type = "string"
    def forward(self, key: str):
        def do_press(p, k):
            p.keyboard.press(k)
            time.sleep(0.5)
            return f"Pressed {k}."
        return BRIDGE.run_command(do_press, key)

class ScrollTool(Tool):
    name = "scroll"
    description = "Scrolls the page by one page height."
    inputs = {"direction": {"type": "string", "description": "'down' or 'up'"}}
    output_type = "string"
    def forward(self, direction: str):
        def do_scroll(p, d):
            vh = p.viewport_size['height']
            scroll_amount = vh if d == "down" else -vh
            p.evaluate(f"window.scrollBy(0, {scroll_amount})")
            time.sleep(1)
            return f"Scrolled {d} by {abs(scroll_amount)}px."
        return BRIDGE.run_command(do_scroll, direction)

class IdentifyWebsiteTool(Tool):
    name = "identify_website"
    description = "Returns DOM structure with bounding boxes for clickable elements."
    inputs = {}
    output_type = "string"
    def forward(self):
        def get_dom_info(p):
            script = """
            () => {
                const elements = Array.from(document.querySelectorAll('button, a, input, select, textarea, [role="button"], [role="link"], [onclick]'));
                return elements.map((el, idx) => {
                    const rect = el.getBoundingClientRect();
                    const tag = el.tagName.toLowerCase();
                    const text = el.innerText?.trim() || el.value || el.placeholder || el.getAttribute('aria-label') || '';
                    const role = el.getAttribute('role') || '';
                    const type = el.getAttribute('type') || '';
                    return {
                        id: idx,
                        tag: tag,
                        text: text.substring(0, 50),
                        role: role,
                        type: type,
                        x: Math.round(rect.left + rect.width / 2),
                        y: Math.round(rect.top + rect.height / 2),
                        width: Math.round(rect.width),
                        height: Math.round(rect.height)
                    };
                }).filter(el => el.width > 0 && el.height > 0);
            }
            """
            return p.evaluate(script)
        
        elements = BRIDGE.run_command(get_dom_info)
        if not elements:
            return "No interactive elements found."
        
        output = "Interactive Elements (use coordinates for clicking):\n"
        for el in elements:
            output += f"[{el['id']}] {el['tag']} \"{el['text']}\" at ({el['x']}, {el['y']}) size:{el['width']}x{el['height']}\n"
        return output

class TempMailTool(Tool):
    name = "temp_mail"
    description = "Manages temporary email: create, check inbox, get verification codes/links."
    inputs = {"action": {"type": "string", "description": "'create' or 'check'"}}
    output_type = "string"
    def forward(self, action: str):
        global TEMP_EMAIL_ADDRESS, TEMP_EMAIL_TOKEN
        try:
            if action == "create":
                acc_resp = requests.post("https://api.mail.tm/accounts", json={
                    "address": f"test{''.join(random.choices(string.ascii_lowercase + string.digits, k=8))}@bugfoo.com",
                    "password": "TestPass123!"
                }, timeout=10)
                acc_resp.raise_for_status()
                acc_data = acc_resp.json()
                TEMP_EMAIL_ADDRESS = acc_data['address']
                
                token_resp = requests.post("https://api.mail.tm/token", json={
                    "address": TEMP_EMAIL_ADDRESS,
                    "password": "TestPass123!"
                }, timeout=10)
                token_resp.raise_for_status()
                TEMP_EMAIL_TOKEN = token_resp.json()['token']
                
                return f"Email created: {TEMP_EMAIL_ADDRESS}"
            
            elif action == "check":
                if not TEMP_EMAIL_TOKEN:
                    return "No email session. Call temp_mail(action='create') first."
                
                headers = {"Authorization": f"Bearer {TEMP_EMAIL_TOKEN}"}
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
                time.sleep(5)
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
    description = "Incrementally updates the results.json file with partial data."
    inputs = {
        "partial_json": {"type": "string", "description": "A JSON string containing the block of data to merge."}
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

# Import the rest of the tools from the original file
# (FinalizeReportTool, InitializeReportTool, StructureReportTool, etc.)
# For brevity, I'll add a note that these should be copied from agent_ui_rater_internvl.py

TEMP_EMAIL_ADDRESS = None
TEMP_EMAIL_TOKEN = None
REPORT_BUFFER = []
SCREENSHOT_LIST = []
CURRENT_PROFILE = None
REPORT_TIMESTAMP = None
MISSION_GOAL = "Standard Sign-up Flow"
CURRENT_URL = "Unknown"

# Note: Add the remaining tool classes (FinalizeReportTool, InitializeReportTool, StructureReportTool)
# and the run_agent function from agent_ui_rater_internvl.py here

def signal_handler(sig, frame):
    print("\nInterrupt received. Closing safely...")
    if BRIDGE:
        BRIDGE.shutdown()
    sys.exit(0)

signal.signal(signal.SIGINT, signal_handler)
signal.signal(signal.SIGTERM, signal_handler)

if __name__ == "__main__":
    print("OpenAI-based UI/UX Testing Agent Ready!")
    print(f"Vision Model: {VISION_MODEL_ID}")
    print(f"Reasoning Model: {REASONER_MODEL_ID}")
    print("\nThis script uses OpenAI GPT-4o for both vision analysis and reasoning.")
    print("Make sure to set your OPENAI_API_KEY environment variable or update the script.")
