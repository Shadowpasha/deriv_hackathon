import os
import json
import time
import re
import cv2
import shutil
import requests
import markdown
from datetime import datetime
from smolagents import Tool
from plyer import notification
try:
    from weasyprint import HTML
    WEASYPRINT_AVAILABLE = True
except ImportError:
    WEASYPRINT_AVAILABLE = False

import scripts.utils as utils
from scripts.vlm_loader import local_vision_request

try:
    from clickup_integration import ClickUpClient, generate_ticket_description
    CLICKUP_AVAILABLE = True
except ImportError:
    CLICKUP_AVAILABLE = False

class ScreenPerceptionTool(Tool):
    name = "perceive_screen"
    description = "PURELY FOR UI RATING & DOCUMENTATION. Analyzes the visual layout via LOCAL InternVL2-1B Vision."
    inputs = {"focus_area": {"type": "string", "description": "Element/area to evaluate."}}
    output_type = "string"

    def forward(self, focus_area: str):
        def get_screen_data(p):
            return p.screenshot(), p.viewport_size, p.content(), p.title(), p.url
        
        screenshot_bytes, v_size, content, title, url = utils.BRIDGE.run_command(get_screen_data)
        
        vw = v_size['width'] if v_size else 390
        vh = v_size['height'] if v_size else 844
        
        prompt = f"Analyze the current mobile screen focusing on: {focus_area}."
        description = local_vision_request(prompt, screenshot_bytes)

        if utils.CURRENT_RUN_DIR:
            screenshots_dir = os.path.join(utils.CURRENT_RUN_DIR, "screenshots")
        else:
            screenshots_dir = os.path.join(utils.ROOT_DIR, "screenshots")
            
        if not os.path.exists(screenshots_dir): os.makedirs(screenshots_dir)
        
        filename = f"screenshot_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
        file_path = os.path.join(screenshots_dir, filename)
        
        with open(file_path, "wb") as f: f.write(screenshot_bytes)
        
        utils.SCREENSHOT_LIST.append({
            "path": file_path, 
            "focus": focus_area, 
            "timestamp": datetime.now().strftime('%Y-%m-%d %H:%M:%S'), 
            "clicks": [],
            "viewport": {"width": vw, "height": vh}
        })
        
        res = f"Viewport Size: {vw}x{vh}\n{description}\n\n[Screenshot saved as {os.path.relpath(file_path, utils.ROOT_DIR)}]"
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
        utils.BRIDGE.run_command(lambda p, ax, ay: p.mouse.click(ax, ay), x, y)
        if utils.SCREENSHOT_LIST:
            utils.SCREENSHOT_LIST[-1]["clicks"].append((x, y))
        time.sleep(1)
        return f"Clicked at ({x}, {y})."

class TypeTool(Tool):
    name = "type_text"
    description = "Types text."
    inputs = {"text": {"type": "string", "description": "The text to type"}}
    output_type = "string"
    def forward(self, text):
        utils.BRIDGE.run_command(lambda p, txt: p.keyboard.type(txt, delay=100), text)
        return f"Typed: {text}"

class PressKeyTool(Tool):
    name = "press_key"
    description = "Presses a key."
    inputs = {"key": {"type": "string", "description": "The key to press (e.g., 'Enter', 'Tab')"}}
    output_type = "string"
    def forward(self, key):
        utils.BRIDGE.run_command(lambda p, k: p.keyboard.press(k), key)
        return f"Pressed: {key}"

class ScrollTool(Tool):
    name = "scroll"
    description = "Scrolls 'up' or 'down'."
    inputs = {"direction": {"type": "string", "description": "'up' or 'down'"}}
    output_type = "string"
    def forward(self, direction):
        delta = 800 if direction == "down" else -800
        utils.BRIDGE.run_command(lambda p, d: p.mouse.wheel(0, d), delta)
        time.sleep(1)
        return f"Scrolled {direction}."

class IdentifyWebsiteTool(Tool):
    name = "identify_website"
    description = "Extracts comprehensive coordinates and semantic info from the live DOM (buttons, links, fields, headings)."
    inputs = {}
    output_type = "string"
    def forward(self):
        def extract_info(page):
            content_text = page.content()
            error_keywords = ["500 Internal Server Error", "502 Bad Gateway", "503 Service Unavailable", "504 Gateway Timeout", "Error 500", "Error 502", "Error 503"]
            for err in error_keywords:
                if err in content_text:
                    utils.LAST_FATAL_ERROR = f"Server Error: {err}"
                    return f"FATAL ERROR DETECTED: Server responded with {err}. STOP IMMEDIATELY and send a desktop notification!"
            
            extract_script = """
            () => {
                const results = [];
                const searchTags = ['button', 'a', 'input', 'textarea', 'select', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', '[role="button"]', '[role="link"]'];
                const elements = document.querySelectorAll(searchTags.join(','));
                elements.forEach(el => {
                    const rect = el.getBoundingClientRect();
                    if (rect.width > 0 && rect.height > 0 && window.getComputedStyle(el).visibility !== 'hidden' && el.offsetParent !== null) {
                        const tag = el.tagName.toLowerCase();
                        const role = el.getAttribute('role') || "";
                        const type = el.getAttribute('type') || "";
                        let text = "";
                        if (tag === 'input' && (type === 'submit' || type === 'button')) text = el.value;
                        else text = el.innerText || el.getAttribute('placeholder') || el.getAttribute('aria-label') || el.getAttribute('title') || el.value || "";
                        text = text.trim().substring(0, 50);
                        results.push({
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
                dom_elements = page.evaluate(extract_script)
                if not dom_elements:
                    return "No significant interactive elements or structure found via DOM extraction."
                
                res = "DOM Analysis Results:\\n\\n"
                headings = [e for e in dom_elements if e['tag'].startswith('h')]
                interactives = [e for e in dom_elements if not e['tag'].startswith('h')]
                
                if headings:
                    res += "PAGE STRUCTURE:\\n"
                    for h in headings:
                        res += f"- [{h['tag']}] {h['text']} at ({h['x']}, {h['y']})\\n"
                    res += "\\n"
                
                if interactives:
                    res += "INTERACTIVE ELEMENTS:\\n"
                    for i in interactives[:40]:
                        role_str = f" [{i['role']}]" if i['role'] else ""
                        res += f"- {i['tag']}{role_str}: \\\"{i['text']}\\\" at ({i['x']}, {i['y']})\\n"
                
                return res
            except Exception as e:
                return f"Error during DOM extraction: {e}"
        
        return utils.BRIDGE.run_command(extract_info)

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
                
                urls = re.findall(r'https?://[^\s<>"]+|www\.[^\s<>"]+', msg_data['text'])
                links_str = "\\n".join([f"- {url}" for url in urls]) if urls else "No links found."
                
                return f"From: {msg_data['from']['address']}\\nSubject: {msg_data['subject']}\\nContent: {msg_data['text']}\\n\\nEXTRACTED LINKS:\\n{links_str}"
            
            return "Invalid action."
        except Exception as e:
            import random
            import string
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
        
        return utils.BRIDGE.run_command(verify_link, url)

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

            try:
                params = {
                    "phone": "60182360513",
                    "text": f"*{title}*\\n{message}",
                    "apikey": "2174324"
                }
                wa_resp = requests.get("https://api.callmebot.com/whatsapp.php", params=params, timeout=10)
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
        utils.REPORT_BUFFER.append(content)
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
            new_data = json.loads(partial_json)
            data = {}
            results_file = os.path.join(utils.CURRENT_RUN_DIR if utils.CURRENT_RUN_DIR else utils.ROOT_DIR, "results.json")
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
                root_results = os.path.join(utils.ROOT_DIR, "results.json")
                with open(root_results, "w") as f:
                    json.dump(data, f, indent=4)
            except: pass
            
            return "JSON report incrementally updated."
        except Exception as e:
            return f"Error updating JSON: {e}"

class InitializeReportTool(Tool):
    name = "initialize_report"
    description = "Initializes the report with the standard header and metadata. Call this AT THE START of your mission."
    inputs = {}
    output_type = "string"

    def forward(self):
        # Header is already pre-filled in run_agent, but we return a confirmation
        return "Report already initialized with header. You can start adding sections."

class StructureReportTool(Tool):
    name = "structure_report"
    description = "Converts the finalized Markdown report into structured JSON data using Regex parsing."
    inputs = {}
    output_type = "string"

    def forward(self):
        if not utils.REPORT_BUFFER:
            return "Error: No report content found."
            
        md_content = "\\n\\n".join(utils.REPORT_BUFFER)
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
            score_match = re.search(r"\\*\\*Overall Score\\*\\*:\\s*(\\d+)", md_content)
            grade_match = re.search(r"\\*\\*Grade\\*\\*:\\s*([A-F])", md_content)
            if score_match: extracted_data["summary"]["overall_score"] = int(score_match.group(1))
            if grade_match: extracted_data["summary"]["grade"] = grade_match.group(1)
            
            if not score_match:
                alt_score = re.search(r"Score.*?:.*?(\\d+)/100", md_content, re.IGNORECASE)
                if not alt_score:
                    alt_score = re.search(r"Score.*?:.*?(\\d+)/10", md_content, re.IGNORECASE)
                    if alt_score: extracted_data["summary"]["overall_score"] = int(alt_score.group(1)) * 10
                else:
                    extracted_data["summary"]["overall_score"] = int(alt_score.group(1))

            report_info = {}
            for key, pattern in [("url", r"\\*\\*URL\\*\\*:\\s*(.+)"), ("test_date", r"\\*\\*Test Date\\*\\*:\\s*(.+)"), 
                               ("environment", r"\\*\\*Environment\\*\\*:\\s*(.+)"), ("resolution", r"\\*\\*Resolution\\*\\*:\\s*(.+)"),
                               ("browser", r"\\*\\*Browser\\*\\*:\\s*(.+)"), ("tester_profile", r"\\*\\*Tester Profile\\*\\*:\\s*(.+)"),
                               ("tester_description", r"\\*\\*Tester Persona\\*\\*:\\s*(.+)"), ("mission_goal", r"\\*\\*Testing Objective\\*\\*:\\s*(.+)"),
                               ("language", r"\\*\\*Language\\*\\*:\\s*(.+)领域")]: # Last one is a joke/fallback
                match = re.search(pattern, md_content)
                if match: report_info[key] = match.group(1).strip()
            
            lang_match = re.search(r"\\*\\*Language\\*\\*:\\s*(.+)", md_content)
            if lang_match: report_info["language"] = lang_match.group(1).strip()
            extracted_data["report_info"] = report_info

            ux_section = re.search(r"## 3\\. UX Flow.*?\\|\\s*Status\\s*\\|(.*?)(?:##|$)", md_content, re.DOTALL)
            if ux_section:
                rows = re.findall(r"\\|\\s*(.*?)\\s*\\|\\s*(.*?)\\s*\\|\\s*(.*?)\\s*\\|\\s*(.*?)\\s*\\|", ux_section.group(1))
                for r in rows:
                    if "..." in r[0] or "Scenario" in r[0] or "---" in r[0]: continue
                    extracted_data["ux_flows"].append({"scenario": r[0].strip(), "expected": r[1].strip(), "actual": r[2].strip(), "status": r[3].strip()})

            resp_section = re.search(r"## 4\\.\\s*Responsiveness.*?\\|(.*?)(?:##|$)", md_content, re.DOTALL | re.IGNORECASE)
            if resp_section:
                rows = re.findall(r"\\|\\s*(.*?)\\s*\\|\\s*(\\d+(?:\\.\\d+)?%?)\\s*\\|", resp_section.group(1))
                for r in rows:
                    if "---" in r[0] or "Device" in r[0]: continue
                    try: pct = float(r[1].strip().replace('%', ''))
                    except: pct = 0
                    extracted_data["responsiveness"].append({"device": r[0].strip(), "percentage": pct})

            ui_section = re.search(r"## 5\\.\\s*UI Consistency.*?\\|\\s*Notes\\s*\\|(.*?)(?:##|$)", md_content, re.DOTALL | re.IGNORECASE)
            if ui_section:
                rows = re.findall(r"\\|\\s*(.*?)\\s*\\|\\s*(.*?)\\s*\\|\\s*(.*?)\\s*\\|", ui_section.group(1))
                for r in rows:
                    if "---" in r[0]: continue
                    extracted_data["ui_consistency"].append({"item": r[0].strip(), "status": r[1].strip().lower(), "notes": r[2].strip()})

            acc_section = re.search(r"## 6\\.\\s*Accessibility(.*?)(?:##|$)", md_content, re.DOTALL | re.IGNORECASE)
            if acc_section:
                checklist_items = re.findall(r"-\\s*\\[([ xX])\\]\\s*(.*?)(?:\\n|$)", acc_section.group(1))
                for mark, text in checklist_items:
                    is_checked = mark.lower() == 'x'
                    extracted_data["accessibility"].append({"item": text.strip(), "checked": is_checked, "status": "pass" if is_checked else "fail"})

            int_section = re.search(r"## 7\\.\\s*Interaction.*?\\|\\s*Result\\s*\\|(.*?)(?:##|$)", md_content, re.DOTALL | re.IGNORECASE)
            if int_section:
                rows = re.findall(r"\\|\\s*(.*?)\\s*\\|\\s*(.*?)\\s*\\|\\s*(.*?)\\s*\\|", int_section.group(1))
                for r in rows:
                    if "---" in r[0] or "Element" in r[0]: continue
                    extracted_data["interactions"].append({"element": r[0].strip(), "expected": r[1].strip(), "result": r[2].strip().lower()})

            issues_section = re.search(r"## \\d+\\.\\s*Issues.*?(?:Steps|Steps to Reproduce).*?\\|(.*?)(?:##|$)", md_content, re.DOTALL | re.IGNORECASE)
            if issues_section:
                rows = re.findall(r"\\|\\s*(\\w+-\\d+)\\s*\\|\\s*(.*?)\\s*\\|\\s*(.*?)\\s*\\|\\s*(.*?)\\s*\\|\\s*(.*?)\\s*\\|", issues_section.group(1))
                for r in rows:
                    if "---" in r[0]: continue
                    extracted_data["issues"].append({"id": r[0].strip(), "type": r[1].strip(), "severity": r[2].strip(), "description": r[3].strip(), "steps": r[4].strip()})

            rec_section = re.search(r"## \\d+\\.\\s*Recommendations.*?\\|\\s*Impact\\s*\\|(.*?)(?:##|$)", md_content, re.DOTALL | re.IGNORECASE)
            if rec_section:
                rows = re.findall(r"\\|\\s*(\\w+-\\d+)\\s*\\|\\s*(.*?)\\s*\\|\\s*(.*?)\\s*\\|", rec_section.group(1))
                for r in rows:
                    if "---" in r[0]: continue
                    extracted_data["recommendations"].append({"id": r[0].strip(), "description": r[1].strip(), "impact": r[2].strip()})

            ui_match = re.search(r"\\*\\*UI Quality\\*\\*:\\s*\\[?(\\d+(?:\\.\\d+)?)\\s*(?:Stars?|/5)?", md_content, re.IGNORECASE)
            ux_match = re.search(r"\\*\\*UX Quality\\*\\*:\\s*\\[?(\\d+(?:\\.\\d+)?)\\s*(?:Stars?|/5)?", md_content, re.IGNORECASE)
            if ui_match: extracted_data['overall_assessment']['ui_quality'] = float(ui_match.group(1))
            if ux_match: extracted_data['overall_assessment']['ux_quality'] = float(ux_match.group(1))
            
            model_thoughts = ""
            persona_section = re.search(r"## 11\\.\\s*Persona Thoughts\\s*(.*?)(?:##|$)", md_content, re.DOTALL | re.IGNORECASE)
            if persona_section: model_thoughts = persona_section.group(1).strip()
            extracted_data['overall_assessment']['model_thoughts'] = model_thoughts

            json_path = os.path.join(utils.CURRENT_RUN_DIR, "results.json")
            base_data = {}
            if os.path.exists(json_path):
                with open(json_path, "r") as f: base_data = json.load(f)
            base_data.update(extracted_data)
            with open(json_path, "w") as f: json.dump(base_data, f, indent=4)
            return "Successfully extracted JSON data via Regex and saved results.json."

        except Exception as e:
            return f"Error extracting JSON: {e}"

class FinalizeReportTool(Tool):
    name = "finalize_report"
    description = "Saves the current markdown report to a file and generates a PDF. Also processes screenshots."
    inputs = {}
    output_type = "string"

    def forward(self):
        if not utils.REPORT_BUFFER:
            return "Report buffer is empty. Use add_to_report first."
            
        report_subdir = utils.CURRENT_RUN_DIR 
        if not os.path.exists(report_subdir): os.makedirs(report_subdir)
        screenshots_dir = os.path.join(report_subdir, "screenshots")
        if not os.path.exists(screenshots_dir): os.makedirs(screenshots_dir)
            
        updated_screenshots = []
        for shot in utils.SCREENSHOT_LIST:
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
                                cv2.circle(overlay, (sx, sy), r_outer, (0, 0, 255), -1)
                                cv2.circle(img, (sx, sy), r_inner1, (255, 255, 255), max(1, int(2 * scale_x)))
                                cv2.circle(img, (sx, sy), r_inner2, (0, 0, 255), -1)
                            alpha = 0.4
                            img = cv2.addWeighted(overlay, alpha, img, 1 - alpha, 0)
                            cv2.imwrite(shot['path'], img)
                    except: pass
                if os.path.abspath(shot['path']) != os.path.abspath(new_path):
                    try: shutil.copy2(shot['path'], new_path)
                    except: pass
                shot['path'] = f"screenshots/{filename}" 
                updated_screenshots.append(shot)

        md_content = "\\n\\n".join(utils.REPORT_BUFFER)
        if updated_screenshots:
            md_content += "\\n\\n## Captured Evidence\\n"
            for i, shot in enumerate(updated_screenshots):
                md_content += f"### {i+1}. {shot.get('focus', 'Observation')}\\n"
                md_content += f"![Screenshot {i+1}]({shot['path']})\\n\\n"
        
        md_path = os.path.join(report_subdir, "report.md")
        with open(md_path, "w") as f: f.write(md_content)
        
        if WEASYPRINT_AVAILABLE:
            try:
                html_content = markdown.markdown(md_content, extensions=['tables', 'fenced_code'])
                styled_html = f"<!DOCTYPE html><html><head><meta charset='UTF-8'><style>body {{ font-family: sans-serif; max-width: 900px; margin: 40px auto; padding: 20px; }} h1 {{ color: #2c3e50; }} img {{ max-width: 55%; margin: 20px auto; display: block; }} table {{ border-collapse: collapse; width: 100%; }} th, td {{ border: 1px solid #ddd; padding: 8px; }} th {{ background-color: #3498db; color: white; }}</style></head><body>{html_content}</body></html>"
                pdf_path = os.path.join(report_subdir, "report.pdf")
                HTML(string=styled_html, base_url=report_subdir).write_pdf(pdf_path)
            except Exception as e: print(f"PDF generation failed: {e}")
        
        clickup_status = ""
        if CLICKUP_AVAILABLE and utils.LAST_FATAL_ERROR:
            try:
                client = ClickUpClient()
                screenshot_path = None
                if utils.SCREENSHOT_LIST:
                    last_shot = utils.SCREENSHOT_LIST[-1]
                    screenshot_path = os.path.join(utils.CURRENT_RUN_DIR, last_shot['path']) if last_shot['path'].startswith('screenshots/') else last_shot['path']
                ticket_url = client.create_task(
                    name=f"🐛 FATAL ERROR: {utils.LAST_FATAL_ERROR} on {utils.CURRENT_URL}",
                    description=generate_ticket_description(issue_summary=f"Fatal server error: {utils.LAST_FATAL_ERROR}", issue_type="Fatal Error", severity="High", context="Automated UI rating", url=utils.CURRENT_URL),
                    priority=1, tags=["automated-testing"], screenshot_path=screenshot_path
                )
                if ticket_url: clickup_status = f"\\n\\n[ClickUp Ticket Created]({ticket_url})"
            except Exception as e: print(f"ClickUp error: {e}")

        return f"Report saved. NOW CALL `structure_report()`.{clickup_status}"

def get_tools():
    return [
        ScreenPerceptionTool(), ClickTool(), TypeTool(), PressKeyTool(),
        ScrollTool(), IdentifyWebsiteTool(), TempMailTool(), FollowVerificationLinkTool(),
        AddToReportTool(), InitializeReportTool(), FinalizeReportTool(),
        StructureReportTool(), UpdateJsonReportTool(), DesktopNotificationTool()
    ]
