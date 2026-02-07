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

#   version 080226 @ 03:00
#   Signup flow + email verification
#   Captcha
#   Tester profile

# --- Screenshot/Image Safety ---
from PIL import ImageFile

ImageFile.LOAD_TRUNCATED_IMAGES = True

# --- Configuration ---
MODEL_ID = "ByteDance-Seed/UI-TARS-2B-SFT" #
OPENROUTER_API_KEY = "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"
REASONER_MODEL_ID = "openrouter/pony-alpha"
DEFAULT_TARGET_URL = "https://home.deriv.com/dashboard/signup?lang=en"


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
            print("Initializing Playwright Bridge in background thread...")
            browser = p.chromium.launch(
                headless=False,
                args=["--no-sandbox", "--disable-setuid-sandbox"]
            )
            # Emulate iPhone 12
            context = browser.new_context(
                **p.devices['iPhone 12'],
                record_video_dir="recordings/",
                args=[
                    f"--disable-extensions-except={extension_path}",
                    f"--load-extension={extension_path}",
                ],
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
                if cmd_func is None:  # Shutdown signal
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

# --- Standardized Report Template (from report_template.pdf) ---
REPORT_TEMPLATE_MD = """
# UI Assessment Report

## 1. Report Information
- **URL**: {url}
- **Test Date**: {date}
- **Environment**: Mobile (iPhone 12 Emulation)
- **Resolution**: 390x844
- **Browser**: Playwright Chromium
- **Tester Level**: Expert (AI Agent)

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
                    print(
                        f"Server error or Rate Limit ({status_code}). Retrying in {wait_time:.1f}s... (Attempt {attempt + 1}/{max_retries})")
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
        "focus_area": {"type": "string",
                       "description": "Element/area to evaluate (e.g., 'consistency', 'accessibility')."}
    }
    output_type = "string"

    def forward(self, focus_area: str):
        # Capture screenshot from the bridge thread
        screenshot_bytes = BRIDGE.run_command(lambda p: p.screenshot())
        image = Image.open(BytesIO(screenshot_bytes))

        prompt = f"""You are a UI Quality Assessment Expert. Generate a PURELY EVALUATIVE report on the current screen.
DO NOT suggest actions or coordinates. Output only analysis.

## Metrics to Evaluate
1. Visual Consistency (Colors, Fonts, Alignment)
2. Accessibility (Contrast, Readability)
3. Interaction Feedback (Does the UI look responsive?)
4. Star Ratings (1-5) for UI and UX

## Context
Analyze the {focus_area} in this screenshot. Your output will be used to populate a technical assessment report.
"""

        messages = [{"role": "user", "content": [
            {"type": "image", "image": image},
            {"type": "text", "text": prompt}
        ]}]

        text = processor.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
        inputs = processor(text=[text], images=[image], return_tensors="pt").to(model.device)

        with torch.no_grad():
            output_ids = model.generate(**inputs, max_new_tokens=400)

        description = processor.decode(output_ids[0][len(inputs.input_ids[0]):], skip_special_tokens=True).strip()

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"screenshot_{timestamp}.png"
        image.save(filename)
        return f"{description}\n\n[Screenshot saved as {filename}]"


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
        delta = -800 if direction == "down" else 800
        BRIDGE.run_command(lambda p, d: p.mouse.wheel(0, d), delta)
        time.sleep(1)
        return f"Scrolled {direction}."


class IdentifyWebsiteTool(Tool):
    name = "identify_website"
    description = "Programmatically analyzes the live DOM to find fields and buttons with their exact coordinates."
    inputs = {}
    output_type = "string"

    def forward(self):
        def extract_info(page):
            # Extract inputs (text, email, password, etc)
            inputs_el = page.query_selector_all(
                'input:not([type="radio"]):not([type="checkbox"]), textarea, [role="textbox"]')
            fields = []
            for i in inputs_el[:15]:
                name = i.get_attribute('name') or i.get_attribute('id') or 'unnamed'
                box = i.bounding_box()
                coord = f"({int(box['x'] + box['width'] / 2)}, {int(box['y'] + box['height'] / 2)})" if box else "Unknown"
                fields.append(f"- [Field] Name: {name}, Pixel-Center: {coord}")

            # Extract Radio Buttons and Checkboxes
            choices_el = page.query_selector_all('input[type="radio"], input[type="checkbox"]')
            choices = []
            for c in choices_el[:15]:
                type_name = c.get_attribute('type')
                name = c.get_attribute('name') or c.get_attribute('id') or 'unnamed'
                is_checked = c.is_checked()
                box = c.bounding_box()
                coord = f"({int(box['x'] + box['width'] / 2)}, {int(box['y'] + box['height'] / 2)})" if box else "Unknown"
                choices.append(
                    f"- [{type_name.capitalize()}] Name: {name}, Checked: {is_checked}, Pixel-Center: {coord}")

            # Extract Select Dropdowns
            selects_el = page.query_selector_all('select')
            selects = []
            for s in selects_el[:10]:
                name = s.get_attribute('name') or s.get_attribute('id') or 'unnamed'
                val = s.evaluate("node => node.value")
                box = s.bounding_box()
                coord = f"({int(box['x'] + box['width'] / 2)}, {int(box['y'] + box['height'] / 2)})" if box else "Unknown"
                selects.append(f"- [Select] Name: {name}, Current Value: {val}, Pixel-Center: {coord}")

            # Extract buttons
            buttons_el = page.query_selector_all('button, [role="button"]')
            btns = []
            for b in buttons_el[:15]:
                text = (b.inner_text() or b.get_attribute('aria-label') or 'Button').strip()
                box = b.bounding_box()
                coord = f"({int(box['x'] + box['width'] / 2)}, {int(box['y'] + box['height'] / 2)})" if box else "Unknown"
                btns.append(f"- [Button] Text: {text}, Pixel-Center: {coord}")

            # Extract visible text (headings, paragraphs, labels)
            text_el = page.query_selector_all('h1, h2, h3, p, label')
            visible_text = []
            for t in text_el:
                content = t.inner_text().strip()
                if content and len(content) > 1:
                    visible_text.append(f"- {content}")

            output = "Playwright Live DOM Analysis:\n"
            if fields: output += "Text Fields:\n" + "\n".join(fields) + "\n"
            if choices: output += "Radios/Checkboxes:\n" + "\n".join(choices) + "\n"
            if selects: output += "Dropdowns:\n" + "\n".join(selects) + "\n"
            if btns: output += "Buttons:\n" + "\n".join(btns) + "\n"
            output += "\nVisible Page Text:\n" + "\n".join(visible_text[:20])
            return output

        return BRIDGE.run_command(extract_info)


# --- Global Session State for Temp Mail (Mail.tm) ---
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
        "email": {"type": "string", "description": "The email address to check (required for 'check' action).",
                  "nullable": True}
    }
    output_type = "string"

    def forward(self, action: str, email: str = None):
        global TEMP_MAIL_SESSION
        try:
            if action == "generate":
                # 1. Get Domain
                domains_resp = requests.get("https://api.mail.tm/domains", timeout=10)
                domains_resp.raise_for_status()
                domain = domains_resp.json()['hydra:member'][0]['domain']

                # 2. Create Account
                username = "".join(random.choices(string.ascii_lowercase + string.digits, k=10))
                password = "".join(random.choices(string.ascii_letters + string.digits, k=12))
                address = f"{username}@{domain}"

                create_resp = requests.post("https://api.mail.tm/accounts", json={
                    "address": address,
                    "password": password
                }, timeout=10)
                create_resp.raise_for_status()

                # 3. Get Token
                token_resp = requests.post("https://api.mail.tm/token", json={
                    "address": address,
                    "password": password
                }, timeout=10)
                token_resp.raise_for_status()
                token = token_resp.json()['token']

                TEMP_MAIL_SESSION["email"] = address
                TEMP_MAIL_SESSION["password"] = password
                TEMP_MAIL_SESSION["token"] = token

                return f"Generated email: {address} (Session active)"

            elif action == "check":
                if not TEMP_MAIL_SESSION["token"]:
                    return "Error: No active email session. Generate an email first."

                headers = {"Authorization": f"Bearer {TEMP_MAIL_SESSION['token']}"}

                # 4. List Messages
                msg_list_resp = requests.get("https://api.mail.tm/messages", headers=headers, timeout=10)
                msg_list_resp.raise_for_status()
                messages = msg_list_resp.json()['hydra:member']

                if not messages:
                    return "Inbox is empty."

                # 5. Read Latest Message
                msg_id = messages[0]['id']
                msg_detail_resp = requests.get(f"https://api.mail.tm/messages/{msg_id}", headers=headers, timeout=10)
                msg_detail_resp.raise_for_status()
                msg_data = msg_detail_resp.json()

                return f"From: {msg_data['from']['address']}\nSubject: {msg_data['subject']}\nContent: {msg_data['text']}"

            return "Invalid action. Use 'generate' or 'check'."
        except Exception as e:
            return f"Mail.tm Error: {str(e)}. Please try again."


class AddToReportTool(Tool):
    name = "add_to_report"
    description = "Appends a section to the assessment report buffer. Use this to build the report INCREMENTALLY."
    inputs = {
        "content": {"type": "string", "description": "Markdown content for a specific section."}
    }
    output_type = "string"

    def forward(self, content: str):
        global REPORT_BUFFER
        REPORT_BUFFER.append(content)
        return f"Section added. Buffer now has {len(REPORT_BUFFER)} sections."


class FinalizeReportTool(Tool):
    name = "finalize_report"
    description = "Compiles all buffered sections and saves the final assessment report as a .txt file."
    inputs = {}
    output_type = "string"

    def forward(self):
        global REPORT_BUFFER
        if not REPORT_BUFFER:
            return "Error: Report buffer is empty. Add sections first."

        final_content = "\n\n".join(REPORT_BUFFER)
        with open("mobile_signup_report.txt", "w") as f:
            f.write(final_content)

        REPORT_BUFFER = []  # Clear for next run
        return "Report finalized and saved successfully as mobile_signup_report.txt."


tools = [
    ScreenPerceptionTool(),
    ClickTool(),
    TypeTool(),
    PressKeyTool(),
    ScrollTool(),
    IdentifyWebsiteTool(),
    TempMailTool(),
    AddToReportTool(),
    FinalizeReportTool()
]
agent = CodeAgent(tools=tools, model=brain_model, max_steps=100)


def signal_handler(sig, frame):
    print("\nInterrupt received. Closing safely...")
    if BRIDGE:
        BRIDGE.shutdown()
    sys.exit(0)


signal.signal(signal.SIGINT, signal_handler)
signal.signal(signal.SIGTERM, signal_handler)


def run_agent():
    user_request = (
            "You are a MOBILE SIGN-UP TESTING AGENT using a RATING-FIRST strategy.\n"
            f"TARGET URL: {DEFAULT_TARGET_URL}\n\n"
            "MISSION:\n"
            "1. THE BROWSER IS ALREADY AT THE SIGN-UP PAGE. DO NOT attempt to navigate or open URLs.\n"
            "2. Every time you encounter a NEW screen, run `perceive_screen` ONCE to rate the UI/UX for the report.\n"
            "3. Use `identify_website()` to map the page fields, PIXEL COORDINATES, VISIBLE TEXT, and element states.\n"
            "4. TRADITIONAL SIGN-UP ONLY: Always use the email-based sign-up flow. NEVER click on Google, Facebook, Apple, or other social login buttons.\n"
            "5. For ALL purposeful actions, use programmatic methods: click by coordinates, then type.\n"
            "   - CLICK TO FOCUS: You MUST `click_at_position(x, y)` on a text field BEFORE using `type_text` to enter data.\n"
            "   - ANTI-DETECTION: Use realistic, non-generic names (e.g., 'Julian Thompson') and plausible emails.\n"
            "6. EMAIL VERIFICATION: If the site asks for email, use `temp_mail(action='generate')` for an address. "
            "   If you need to check the code, use `temp_mail(action='check', email='...')`. Wait 10-15s between checks if needed.\n"
            "7. STABLE INCREMENTAL REPORTING: Build your 12-section report PIECE BY PIECE to avoid syntax errors.\n"
            "   - Whenever you finish analyzing a section (e.g., UI Consistency, Accessibility), call `add_to_report(content=\"... section content ...\")`.\n"
            "   - Fill out all 12 sections of the provided template incrementally.\n"
            "   - ONCE REPORTING IS COMPLETE, call `finalize_report()` to save the file.\n\n"
            "REPORT TEMPLATE:\n"
            + REPORT_TEMPLATE_MD.replace("{url}", DEFAULT_TARGET_URL).replace("{date}",
                                                                              datetime.now().strftime("%Y-%m-%d")) +
            "\n\nRULES:\n"
            "- Perform actions ONE BY ONE.\n"
            "- UNLIMITED steps allowed.\n"
            "- PROCEED until completion or an INSURMOUNTABLE roadblock.\n"
    )

    agent = CodeAgent(
        tools=tools,
        model=brain_model,
        max_steps=100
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
    BRIDGE = PlaywrightBridge()
    run_agent()