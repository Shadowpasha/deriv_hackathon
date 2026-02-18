import os
import sys
import json
import signal
import argparse
from datetime import datetime
from dotenv import load_dotenv
from smolagents import CodeAgent

# Import from our new modules
import scripts.utils as utils
from scripts.playwright_bridge import PlaywrightBridge
from scripts.llm_loader import OpenRouterModel
from scripts.tools import get_tools

# Re-export for frontend compatibility
BRIDGE = None
RUNS_DIR = utils.RUNS_DIR

# Load environment variables
load_dotenv()

OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
REASONER_MODEL_ID = os.getenv("REASONER_MODEL_ID", "stepfun/step-3.5-flash:free")

def signal_handler(sig, frame):
    print("\nInterrupt received. Closing safely...")
    if utils.BRIDGE or BRIDGE:
        b = utils.BRIDGE or BRIDGE
        b.shutdown()
    sys.exit(0)

try:
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)
except ValueError:
    print("Warning: Could not register signal handlers (likely running in a non-main thread).")

def run_agent(profile_key, target_url=None, language='English', ux_requirements=None, ui_requirements=None, device_name=None, browser_type=None, resolution=None, custom_mission=None):
    utils.CURRENT_URL = target_url or utils.DEFAULT_TARGET_URL
    if not utils.REPORT_TIMESTAMP:
        utils.REPORT_TIMESTAMP = datetime.now().strftime("%Y%m%d_%H%M%S")
    
    if not utils.CURRENT_RUN_DIR:
        utils.CURRENT_RUN_DIR = os.path.join(utils.RUNS_DIR, utils.REPORT_TIMESTAMP)
        if not os.path.exists(utils.CURRENT_RUN_DIR):
            os.makedirs(utils.CURRENT_RUN_DIR)
            
    # Ensure screenshots dir exists
    screenshots_dir = os.path.join(utils.CURRENT_RUN_DIR, "screenshots")
    if not os.path.exists(screenshots_dir):
        os.makedirs(screenshots_dir)
        
    if utils.BRIDGE:
        utils.BRIDGE.target_url = target_url or utils.DEFAULT_TARGET_URL
        utils.BRIDGE.initialized.wait()
        
    if profile_key and str(profile_key).startswith("Custom:"):
        custom_desc = profile_key[7:].strip()
        profile = {
            "name": "Custom Explorer",
            "tech_level": "Average",
            "description": custom_desc,
            "behavior": f"Behave according to this description: {custom_desc}"
        }
    else:
        profile = utils.USER_PROFILES.get(profile_key, utils.USER_PROFILES["AVERAGE"])
        
    utils.CURRENT_PROFILE = profile
    profile_info = f"PERSONA: {profile['name']}\nTECH LEVEL: {profile['tech_level']}\nPRIMARY LANGUAGE: {language}\nDESCRIPTION: {profile['description']}\nBEHAVIOR: {profile['behavior']}"
    
    brain = OpenRouterModel(OPENROUTER_API_KEY, REASONER_MODEL_ID)
    agent_tools = get_tools()
    agent = CodeAgent(tools=agent_tools, model=brain, max_steps=150, verbosity_level=2)
    
    current_url = target_url or utils.DEFAULT_TARGET_URL
    device_name = utils.BRIDGE.device_name if utils.BRIDGE else "Unknown"
    viewport = f"{utils.BRIDGE.viewport_size['width']}x{utils.BRIDGE.viewport_size['height']}" if utils.BRIDGE else "Unknown"
    browser = utils.BRIDGE.browser_type if utils.BRIDGE else "Unknown"
    
    report_header = utils.REPORT_TEMPLATE_MD.format(
        url=current_url,
        date=datetime.now().strftime("%Y-%m-%d"),
        device_name=device_name,
        viewport=viewport,
        browser_info=browser,
        profile_name=profile['name'],
        profile_level=profile['tech_level'],
        profile_desc=profile['description'],
        mission_goal=utils.MISSION_GOAL,
        language=language
    )
    
    # Pre-fill report buffer
    utils.REPORT_BUFFER = [report_header]

    ux_reqs_str = "\n".join([f"- {req}" for req in (ux_requirements or [])])
    ui_reqs_str = "\n".join([f"- {req}" for req in (ui_requirements or [])])
    
    agent_type = "TESTING AGENT"
    if custom_mission:
        agent_type = "CUSTOM TESTING AGENT"
        mission_goal = f"CUSTOM MISSION: {custom_mission}"
        utils.MISSION_GOAL = custom_mission
    else:
        agent_type = "SIGN-UP TESTING AGENT"
        mission_goal = "MISSION: Complete the traditional Sign-up flow using the email method."
        utils.MISSION_GOAL = "Standard Sign-up Flow"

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
        "0. **INITIALIZATION SEQUENCE (MANDATORY)**: Your FIRST step MUST be to call `identify_website()`. Your SECOND step MUST be to call `perceive_screen()`. Do NOT deviate from this start sequence.\n"
        "1. **CODE FORMATTING (CRITICAL)**: You MUST enclose all code/tool calls in <code> and </code> tags. DO NOT use markdown backticks for code execution.\n"
        "2. **ABSOLUTELY ONE STEP AT A TIME (CRITICAL - DO NOT CHAIN TOOLS)**: You are FORBIDDEN from chaining multiple tool calls in one turn. Execute EXACTLY ONE tool, then WAIT for the observation. DO NOT plan multiple steps ahead. DO NOT write lists of future actions.\n"
        "3. **DOM-FIRST STRATEGY (CRITICAL)**: ALWAYS call `identify_website()` FIRST on every screen AND after EVERY action (click, type, scroll).\n"
        "4. **USE COORDINATES FROM DOM**: When clicking buttons or fields, ALWAYS use the exact pixel coordinates from the MOST RECENT `identify_website()` output.\n"
        "5. **VISION ONLY FOR NEW SCREENS**: Call `perceive_screen` ONLY when you reach a completely NEW screen. Use it ONCE per new screen for visual assessment, then rely on DOM coordinates.\n"
        "6. **REQUIRED REPORT SECTIONS**: While testing, gather data for UI Consistency, Accessibility, Interactions, and Responsiveness.\n"
        "7. **STRICT REPORTING FRAMEWORK (CRITICAL)**: Use the headers ## 2. Test Results Summary, ## 3. UX Flow, etc. as specified.\n"
        "8. **ACTIONABLE ONLY**: Every entry in tables MUST be a concrete bug or specific improvement.\n"
        "9. **VISUAL CRITICISM (CRITICAL)**: Be extremely critical of the UI layout.\n"
        "10. **TWO-PHASE WORKFLOW (CRITICAL)**: PHASE 1: TESTING & EXPLORATION, PHASE 2: REPORTING.\n"
        "11. **EMAIL VERIFICATION**: ALWAYS use `temp_mail` for a real email address.\n"
    )
    
    results_file = os.path.join(utils.CURRENT_RUN_DIR, "results.json")
    base_skeleton = {"report_info": {}, "summary": {"overall_score": 0, "grade": "Running..."}}
    
    info = base_skeleton["report_info"]
    info["url"] = target_url or utils.DEFAULT_TARGET_URL
    info["test_date"] = datetime.now().strftime("%Y-%m-%d")
    info["tester_profile"] = profile['name']
    info["language"] = language
    info["status"] = "Running"
    
    if device_name: info["environment"] = device_name
    if browser_type: info["browser"] = browser_type
    if resolution: info["resolution"] = resolution
    
    try:
        with open(results_file, "w") as f:
            json.dump(base_skeleton, f, indent=4)
        root_results = os.path.join(utils.ROOT_DIR, "results.json")
        with open(root_results, "w") as f:
            json.dump(base_skeleton, f, indent=4)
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
        if utils.BRIDGE or BRIDGE:
            b = utils.BRIDGE or BRIDGE
            b.shutdown()

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", choices=list(utils.USER_PROFILES.keys()), default="AVERAGE")
    parser.add_argument("--url", help="Target URL for testing", default=utils.DEFAULT_TARGET_URL)
    args = parser.parse_args()
    
    utils.BRIDGE = PlaywrightBridge(target_url=args.url)
    BRIDGE = utils.BRIDGE
    try: 
        run_agent(args.profile, target_url=args.url)
    except KeyboardInterrupt:
        if utils.BRIDGE or BRIDGE: 
            b = utils.BRIDGE or BRIDGE
            b.shutdown()
