import os
import time
import threading
import queue
from playwright.sync_api import sync_playwright
import scripts.utils as utils

class PlaywrightBridge:
    def __init__(self, target_url, device_name="iPhone 12", browser_type="Chrome", resolution="390x844", extension_path="chromium/", record_video_dir="recordings/"):
        self.target_url = target_url
        self.device_name = device_name
        self.browser_type = browser_type.lower()
        self.resolution = resolution
        
        script_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        
        if not os.path.isabs(record_video_dir):
            self.record_video_dir = os.path.abspath(os.path.join(script_dir, record_video_dir))
        else:
            self.record_video_dir = os.path.abspath(record_video_dir)
        
        if not os.path.isabs(extension_path):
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
                "--use-gl=desktop",
            ]
            
            print(f"DEBUG: extension_path = {extension_path}")
            ext_dirs = []
            if os.path.exists(extension_path):
                root_manifest = os.path.join(extension_path, "manifest.json")
                if os.path.exists(root_manifest):
                    ext_dirs.append(os.path.abspath(extension_path))
                    print(f"✅ DEBUG: Found extension in ROOT: {extension_path}")
                else:
                    print(f"❌ DEBUG: No manifest.json found at root: {extension_path}")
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
                "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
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
                    if w < 768:
                        device_config["is_mobile"] = device_config.get("is_mobile", True)
                        device_config["has_touch"] = device_config.get("has_touch", True)
                except:
                    pass

            device_config.pop("default_browser_type", None)

            # Ensure CURRENT_RUN_DIR is set or use default
            run_dir = utils.CURRENT_RUN_DIR or os.path.join(utils.ROOT_DIR, "runs", "default")
            user_data_dir = os.path.join(run_dir, "user_data")
            if not os.path.exists(user_data_dir):
                os.makedirs(user_data_dir)

            context = browser_engine.launch_persistent_context(
                user_data_dir,
                headless=False,
                chromium_sandbox=False,
                args=launch_args,
                record_video_dir=self.record_video_dir,
                **device_config
            )
            page = context.pages[0] if context.pages else context.new_page()
            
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
