import os
from playwright.sync_api import sync_playwright

def run():
    with sync_playwright() as p:
        extension_path = os.path.abspath("./chromium")
        user_data_dir = os.path.abspath("./user_data")
        video_dir = os.path.abspath("recordings/")

        if not os.path.exists(video_dir):
            os.makedirs(video_dir)

        device_config = p.devices['iPhone 12']
        filtered_config = {k: v for k, v in device_config.items() if k != 'default_browser_type'}

        print("Launching browser with extension and mobile emulation...")

        context = p.chromium.launch_persistent_context(
            user_data_dir,
            **filtered_config,
            headless=False,
            record_video_dir=video_dir,
            args=[
                f"--disable-extensions-except={extension_path}",
                f"--load-extension={extension_path}",
            ],
        )

        page = context.pages[0] if context.pages else context.new_page()

        print("Navigating to Captcha demo page...")
        page.goto("https://nopecha.com/captcha/recaptcha#easy")

        print("-" * 50)
        print("SYSTEM ACTIVE:")
        print("1. The extension should now be attempting to solve the captcha.")
        print("2. Video is being recorded to the 'recordings/' folder.")
        print("3. TO STOP AND SAVE VIDEO: Press [ENTER] in this terminal.")
        print("-" * 50)

        input("Press Enter here to finish session and save the recording...")

        print("Closing session... please wait for video to save.")
        context.close()

if __name__ == "__main__":
    run()