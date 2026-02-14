#!/usr/bin/env python3
"""
Simple Playwright Chromium test script
Launches a browser with extensions for manual testing
"""
import os
import time
from playwright.sync_api import sync_playwright

# Configuration
TARGET_URL = "https://home.deriv.com/dashboard/signup-email?residence=aw&utm_source="
EXTENSION_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "chromium")
DEVICE_NAME = "iPhone 12"  # Or use None for desktop
RESOLUTION = "390x844"  # Or "1920x1080" for desktop

def main():
    print("🚀 Starting Playwright Chromium Test Browser...")
    print(f"📍 URL: {TARGET_URL}")
    print(f"📱 Device: {DEVICE_NAME}")
    print(f"📐 Resolution: {RESOLUTION}")
    
    with sync_playwright() as p:
        # Scan for extensions
        ext_dirs = []
        if os.path.exists(EXTENSION_PATH):
            print(f"\n🔍 Scanning for extensions in: {EXTENSION_PATH}")
            for entry in os.scandir(EXTENSION_PATH):
                if entry.is_dir():
                    manifest_path = os.path.join(entry.path, "manifest.json")
                    if os.path.exists(manifest_path):
                        abs_path = os.path.abspath(entry.path)
                        ext_dirs.append(abs_path)
                        print(f"   ✅ Found: {entry.name}")
        
        # Build launch arguments
        launch_args = [
            "--disable-blink-features=AutomationControlled",
            "--no-sandbox",
            "--disable-setuid-sandbox",
        ]
        
        if ext_dirs:
            ext_str = ",".join(ext_dirs)
            print(f"\n🔌 Loading {len(ext_dirs)} extension(s)")
            launch_args.extend([
                f"--disable-extensions-except={ext_str}",
                f"--load-extension={ext_str}",
            ])
        else:
            print("\n⚠️  No extensions found")
        
        # Device configuration
        device_config = {}
        if DEVICE_NAME and DEVICE_NAME in p.devices:
            device_config = p.devices[DEVICE_NAME].copy()
            print(f"\n📱 Using device profile: {DEVICE_NAME}")
        
        # Custom resolution
        if RESOLUTION and "x" in RESOLUTION:
            w, h = map(int, RESOLUTION.split("x"))
            device_config["viewport"] = {"width": w, "height": h}
            print(f"📐 Viewport: {w}x{h}")
        
        # Remove unsupported keys
        device_config.pop("default_browser_type", None)
        
        # Create user data directory
        user_data_dir = os.path.join(os.path.dirname(__file__), "test_browser_data")
        os.makedirs(user_data_dir, exist_ok=True)
        
        print(f"\n🌐 Launching Chromium...")
        print(f"💾 User data: {user_data_dir}")
        
        # Launch browser
        context = p.chromium.launch_persistent_context(
            user_data_dir,
            headless=False,
            chromium_sandbox=False,  # Required for extensions
            args=launch_args,
            **device_config
        )
        
        page = context.pages[0] if context.pages else context.new_page()
        
        # Navigate to target URL
        print(f"\n🔗 Navigating to: {TARGET_URL}")
        page.goto(TARGET_URL, timeout=60000)
        
        print("\n" + "="*80)
        print("✅ Browser is ready for testing!")
        print("="*80)
        print("\nTips:")
        print("  • Check chrome://extensions to verify extensions loaded")
        print("  • The browser will stay open until you close this script")
        print("  • Press Ctrl+C to close the browser and exit")
        print("="*80 + "\n")
        
        # Keep browser open
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            print("\n\n👋 Closing browser...")
            context.close()
            print("✅ Done!")

if __name__ == "__main__":
    main()
