from flask import Flask, render_template, request, redirect, url_for, session, make_response, Response, stream_with_context, send_file
import os
import sys
from datetime import datetime
import json
import random
import threading
import queue
import time
from dotenv import load_dotenv

load_dotenv()

# Add parent directory to path to import agent
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Import agent module
try:
    from agent_ui_rater_internvl import run_agent, PlaywrightBridge, BRIDGE, RUNS_DIR
    AGENT_AVAILABLE = True
except ImportError as e:
    print(f"Warning: Could not import agent: {e}")
    AGENT_AVAILABLE = False

app = Flask(__name__)
app.secret_key = os.urandom(24)

# Add utility functions to Jinja2
app.jinja_env.globals.update(min=min, max=max)

# Simple file-based history storage
PARENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HISTORY_FILE = os.path.join(PARENT_DIR, 'test_history.json')
RUNS_DIR = os.path.join(PARENT_DIR, 'runs')

# ============================================
# LOG STREAMING FOR REAL-TIME UPDATES
# ============================================

# Global log queue for SSE streaming
log_queue = queue.Queue()
active_test = False

class LogCapture:
    """Capture agent logs and push to SSE queue"""
    def __init__(self):
        self.step_count = 0
        
    def log_step(self, step_number, title, message, code=None):
        """Add a log entry to the queue"""
        log_entry = {
            'type': 'step',
            'step_number': step_number,
            'title': title,
            'message': message,
            'code': code,
            'timestamp': time.time()
        }
        log_queue.put(log_entry)
    
    def log_complete(self):
        """Signal test completion"""
        log_queue.put({'type': 'complete'})
    
    def log_error(self, message):
        """Signal an error"""
        log_queue.put({'type': 'error', 'message': message})

# Global log capture instance
log_capture = LogCapture()

class AgentLogStream:
    """Captures stdout from smolagents and sends to log_capture"""
    def __init__(self, original_stdout, log_capture):
        self.terminal = original_stdout
        self.log_capture = log_capture
        self.step_counter = 4  # Start after initial setup steps
        self.buffer = ""
        self.last_step_time = time.time()
        self.current_step_number = None  # Track current step being accumulated
        
    def write(self, message):
        # Always write to terminal
        self.terminal.write(message)
        
        # Process for log streaming
        if not message.strip():
            return
        
        import re
        
        # Check if we're starting a new step (━━━ Step X ━━━) - handles both unicode box and dash
        step_start_pattern = r'[━─-]{5,}\s*Step\s+(\d+)\s*[━─-]{5,}'
        step_start_match = re.search(step_start_pattern, message)
        
        # Check if step is complete (duration pattern)
        duration_pattern = r'\[Step\s+(\d+):\s+Duration\s+[\d.]+\s+seconds\]'
        duration_match = re.search(duration_pattern, message)
        
        if step_start_match:
            # Flush previous step before starting new one
            if self.buffer.strip() and self.current_step_number is not None:
                self._flush_current_step()
                self.buffer = ""
            
            # Store the new step number
            self.current_step_number = step_start_match.group(1)
        
        # Add message to buffer (always accumulate)
        self.buffer += message
        
        # Also flush when we see duration marker (for the last step or if step marker was missed)
        if duration_match and self.buffer.strip() and self.current_step_number is not None:
            self._flush_current_step()
            self.buffer = ""
            self.current_step_number = None
    
    def _flush_current_step(self):
        """Flush the current step buffer and create a log entry"""
        if not self.buffer.strip():
            return
        
        import re
        
        # Clean up the message
        clean_message = self.buffer.strip()
        # Remove ANSI codes
        clean_message = re.sub(r'\x1b\[[0-9;]*m', '', clean_message)
        
        # Remove the step header (━━━ Step X ━━━)
        clean_message = re.sub(r'━+\s*Step\s+\d+\s*━+\s*\n?', '', clean_message)
        
        # Remove the step footer ([Step X: Duration X.XX seconds])
        clean_message = re.sub(r'\[Step\s+\d+:\s+Duration\s+[\d.]+\s+seconds\]\s*', '', clean_message)
        
        clean_message = clean_message.strip()
        
        # Extract code if present - do this BEFORE title generation
        code = None
        if "<code>" in self.buffer and "</code>" in self.buffer:
            try:
                start = self.buffer.index("<code>") + 6
                end = self.buffer.index("</code>")
                code = self.buffer[start:end].strip()
                clean_message = self.buffer[:start-6] + self.buffer[end+7:]
            except:
                pass
        elif "```python" in self.buffer and "```" in self.buffer:
            try:
                start = self.buffer.index("```python") + 9
                end = self.buffer.index("```", start)
                code = self.buffer[start:end].strip()
                clean_message = self.buffer[:start-9] + self.buffer[end+3:]
            except:
                pass

        # Determine the type of output
        output_type = "Agent Step"  # Default
        
        if "Error" in clean_message or "Exception" in clean_message or "Traceback" in clean_message:
            output_type = "Error"
        elif "Warning" in clean_message or "warning" in clean_message:
            output_type = "Warning"
        elif "Execution logs:" in clean_message or "Out:" in clean_message:
            output_type = "Execution Log"
        elif "Executing parsed code:" in clean_message or "─ Executing parsed code:" in clean_message:
            output_type = "Executing Code"
        elif "Output message of the LLM:" in clean_message:
            output_type = "LLM Output"
        elif "Calling tool:" in clean_message:
            output_type = "Tool Call"
        elif "Tool output:" in clean_message:
            output_type = "Tool Output"
        
        # Determine the tool name if possible
        tool_name = ""
        if code:
            # Try to extract function name from code e.g. click_at_position(197, 433)
            import re as re_tool
            match = re_tool.search(r'([a-zA-Z_]\w*)\(', code)
            if match:
                tool_name = f": {match.group(1)}"
        elif output_type != "Agent Step":
            tool_name = f": {output_type}"
        
        # Create title as requested: Step Number + Tool called
        title = f"Step {self.current_step_number}{tool_name}"
        
        if clean_message or code:
            self.log_capture.log_step(
                self.step_counter,
                title,
                clean_message,
                code
            )
            self.step_counter += 1
            self.last_step_time = time.time()
    
    def flush(self):
        self.terminal.flush()
        # Flush any remaining buffer when stdout is flushed
        if self.buffer.strip() and self.current_step_number is not None:
            self._flush_current_step()
            self.buffer = ""
            self.current_step_number = None

def load_history():
    """Load test history directly from runs directory"""
    history = []
    if not os.path.exists(RUNS_DIR):
        return []
        
    try:
        # List all run directories
        run_dirs = [d for d in os.listdir(RUNS_DIR) if os.path.isdir(os.path.join(RUNS_DIR, d))]
        
        for run_id in run_dirs:
            results_path = os.path.join(RUNS_DIR, run_id, "results.json")
            if os.path.exists(results_path):
                try:
                    with open(results_path, 'r') as f:
                        data = json.load(f)
                        
                    # Extract summary data for the list
                    summary = data.get('summary', {})
                    report_info = data.get('report_info', {})
                    
                    history.append({
                        'run_id': run_id,
                        'url': report_info.get('url', 'Unknown'),
                        'date': report_info.get('test_date', 'Unknown'),
                        'score': summary.get('overall_score', 0),
                        'device': report_info.get('environment', 'Unknown'),
                        'passed_tests': summary.get('passed_tests', 0),
                        'total_tests': summary.get('total_tests', 0)
                    })
                except:
                    continue
        
        # Sort by run_id (timestamp) descending
        history.sort(key=lambda x: x['run_id'], reverse=True)
        return history
    except Exception as e:
        print(f"Error loading history: {e}")
        return []

def save_history(history_entry):
    """Save is now implicit via file system, but we keep this for compatibility or logging"""
    pass

@app.route('/')
def index():
    """Page 1: URL Input with configuration options"""
    history = load_history()
    return render_template('page1.html', history=history)

@app.route('/run-test', methods=['POST'])
def run_test():
    """Process URL and configuration, redirect to page 2"""
    url = request.form.get('url', '').strip()
    if not url:
        return redirect(url_for('index'))
    
    # Store basic configuration in session
    session['test_url'] = url
    session['test_date'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    session['device'] = request.form.get('environment', 'Desktop')
    
    # Store browser
    session['browser'] = request.form.get('browser', 'Chrome')
    
    session['tester_level'] = request.form.get('tester_level', 'AVERAGE')
    session['language'] = request.form.get('language', 'English')
    
    # Clean up resolution string (e.g., "390x844 (iPhone 12)" -> "390x844")
    raw_res = request.form.get('resolution', '390x844')
    clean_res = raw_res.split(' ')[0] if raw_res else '390x844'
    session['resolution'] = clean_res
    
    return redirect(url_for('configure'))

@app.route('/configure')
def configure():
    """Page 2: Test Configuration"""
    if 'test_url' not in session:
        return redirect(url_for('index'))
    return render_template('page2.html')

@app.route('/stream-logs')
def stream_logs():
    """SSE endpoint for streaming logs"""
    def generate():
        """Generate SSE events from log queue"""
        heartbeat_count = 0
        while True:
            try:
                # Wait for log entry with timeout
                log_entry = log_queue.get(timeout=1)
                
                # Send SSE event
                yield f"data: {json.dumps(log_entry)}\n\n"
                
                # Check if test is complete
                if log_entry.get('type') == 'complete' or log_entry.get('type') == 'error':
                    break
                    
            except queue.Empty:
                # Send heartbeat to keep connection alive (every 30 seconds)
                heartbeat_count += 1
                if heartbeat_count >= 30:
                    yield ": heartbeat\n\n"
                    heartbeat_count = 0
                continue
                
    return Response(stream_with_context(generate()), mimetype='text/event-stream')

def run_agent_with_logging(url, browser, resolution, tester_level, language, ux_requirements, ui_requirements, custom_mission):
    """Run agent and capture logs for streaming"""
    
    log_capture.log_step(0, "Initializing Agent", "Setting up browser and loading target URL...")
    
    if AGENT_AVAILABLE:
        try:
            profile_mapping = {
                'Retired Librarian (Very Low Tech)': 'VERY_INEXPERIENCED',
                'Retail Manager (Average Tech)': 'AVERAGE',
                'Software Engineer (High Tech)': 'TECH_SAVVY',
                'VERY_INEXPERIENCED': 'VERY_INEXPERIENCED',
                'AVERAGE': 'AVERAGE',
                'TECH_SAVVY': 'TECH_SAVVY'
            }
            agent_profile = profile_mapping.get(tester_level, 'AVERAGE')
            
            log_capture.log_step(1, "Setting Up Browser", f"Initializing {browser} browser with {resolution} resolution...")
            
            # Import agent module
            from agent_ui_rater_internvl import run_agent, PlaywrightBridge
            import agent_ui_rater_internvl as agent_module
            
            # Reset globals
            agent_module.REPORT_BUFFER = []
            agent_module.SCREENSHOT_LIST = []
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            agent_module.REPORT_TIMESTAMP = timestamp
            
            run_dir = os.path.join(RUNS_DIR, timestamp)
            if not os.path.exists(run_dir):
                os.makedirs(run_dir)
            
            agent_module.CURRENT_RUN_DIR = run_dir
            
            log_capture.log_step(2, "Initializing Playwright", "Setting up browser automation...")
            
            # Determine device name based on resolution
            device_name = 'Desktop'
            if 'x' in resolution:
                try:
                    w, h = map(int, resolution.split('x'))
                    if w <= 480:
                        device_name = 'iPhone 12'
                    elif w <= 768:
                        device_name = 'iPad'
                except:
                    pass
            
            agent_module.BRIDGE = PlaywrightBridge(
                target_url=url, 
                device_name=device_name, 
                browser_type=browser, 
                resolution=resolution, 
                record_video_dir=run_dir
            )
            
            log_capture.log_step(3, "Starting Agent Execution", "Agent is now testing the website...")
            
            # CAPTURE STDOUT TO STREAM AGENT LOGS
            old_stdout = sys.stdout
            sys.stdout = AgentLogStream(old_stdout, log_capture)
            
            try:
                # Run agent - stdout will be captured
                run_agent(
                    agent_profile,
                    target_url=url,
                    language=language,
                    ux_requirements=ux_requirements,
                    ui_requirements=ui_requirements,
                    custom_mission=custom_mission,
                    device_name=device_name,
                    browser_type=browser,
                    resolution=resolution
                )
                
                # Restore stdout
                sys.stdout = old_stdout
                
                log_capture.log_complete()
                
            except Exception as e:
                # Restore stdout on error
                sys.stdout = old_stdout
                raise e
            
        except Exception as e:
            log_capture.log_error(f"Agent execution failed: {str(e)}")
            import traceback
            traceback.print_exc()
    else:
        # Simulation mode (for testing without agent)
        simulate_agent_steps()
        log_capture.log_complete()

def simulate_agent_steps():
    """Simulate agent execution (REPLACE with real agent integration)"""
    steps = [
        ("Step 1: identify_website", "Calling identify_website() to get DOM coordinates...", "page_info = identify_website()"),
        ("Step 2: Identifying Elements", "Found sign-up form with email input at coordinates (450, 320)", None),
        ("Step 3: mouse_move", "Using mouse_move() and click() to focus on email field", "mouse_move(450, 320)\nclick(450, 320)"),
        ("Step 4: keyboard_type", "Typing test email into the form", "keyboard_type('test@example.com')"),
        ("Step 5: perceive_screen", "Checking form validation and button states", "perceive_screen()"),
        ("Step 6: click", "Attempting to submit the form", "click(500, 400)"),
        ("Step 7: identify_website", "Analyzing response and navigation", "identify_website()"),
        ("Step 8: add_to_report", "Adding observations to report", "add_to_report('# Summary\\nSign-up flow tested successfully')"),
        ("Step 9: finalize_report", "Generating JSON and embedding screenshots", "finalize_report()"),
    ]
    
    for i, (title, message, code) in enumerate(steps, 1):
        log_capture.log_step(i, title, message, code)
        time.sleep(2)  # Simulate processing time

@app.route('/results', methods=['GET', 'POST'])
def results():
    """Page 3: Dashboard Results"""
    url = session.get('test_url')
    test_date = session.get('test_date')
    device = session.get('device', 'Desktop')
    tester_level = session.get('tester_level', 'Expert')
    language = session.get('language', 'English')
    
    if not url:
        return redirect(url_for('index'))
    
    # Get configuration from page2
    if request.method == 'POST':
        # Store UX flows
        ux_flows = request.form.getlist('ux_flow')
        custom_flow_names = request.form.getlist('custom_flow_name[]')
        custom_flow_descriptions = request.form.getlist('custom_flow_description[]')
        custom_objective = request.form.get('custom_objective', '')
        
        # Store UI checks
        ui_checks = request.form.getlist('ui_check')
        custom_ui_requirements = request.form.getlist('custom_ui_requirement[]')
        
        # Store in session
        session['ux_flows'] = ux_flows
        session['custom_flows'] = [
            {'name': name, 'description': desc} 
            for name, desc in zip(custom_flow_names, custom_flow_descriptions)
            if name.strip()
        ]
        session['ui_checks'] = ui_checks
        session['custom_ui'] = [req for req in custom_ui_requirements if req.strip()]
        session['custom_objective'] = custom_objective
        
        # Collect requirements for agent
        ux_reqs = []
        for flow in session.get('ux_flows', []):
            if flow == 'signup': ux_reqs.append("Sign-up flow completion")
        for custom in session.get('custom_flows', []):
            ux_reqs.append(f"Custom Flow: {custom['name']} ({custom['description']})")
            
        ui_reqs = []
        ui_mapping = {
            'color': 'Color usage matches design tokens',
            'typography': 'Typography consistency (fonts, sizes, weights)',
            'spacing': 'Spacing & alignment precision',
            'icons': 'Icons & imagery style matching',
            'branding': 'Branding and logo application'
        }
        for check in session.get('ui_checks', []):
            if check in ui_mapping: ui_reqs.append(ui_mapping[check])
        for custom in session.get('custom_ui', []):
            ui_reqs.append(f"Custom Requirement: {custom}")
        
        browser = session.get('browser', 'Chrome')
        resolution = session.get('resolution', '390x844')
        
        # Start agent in background thread
        def run_agent_background():
            global active_test
            active_test = True
            
            try:
                # Clear queue
                while not log_queue.empty():
                    log_queue.get()
                
                # Run agent with logging
                run_agent_with_logging(url, browser, resolution, tester_level, language, ux_reqs, ui_reqs, custom_objective)
                
            except Exception as e:
                log_capture.log_error(str(e))
                import traceback
                traceback.print_exc()
            finally:
                active_test = False
        
        thread = threading.Thread(target=run_agent_background)
        thread.daemon = True
        thread.start()
        
        # Return immediately - SSE will stream logs
        return '', 200
    
    # GET request - load most recent results
    # Collect requirements for display
    ux_reqs = []
    for flow in session.get('ux_flows', []):
        if flow == 'signup': ux_reqs.append("Sign-up flow completion")
    for custom in session.get('custom_flows', []):
        ux_reqs.append(f"Custom Flow: {custom['name']} ({custom['description']})")
        
    ui_reqs = []
    ui_mapping = {
        'color': 'Color usage matches design tokens',
        'typography': 'Typography consistency (fonts, sizes, weights)',
        'spacing': 'Spacing & alignment precision',
        'icons': 'Icons & imagery style matching',
        'branding': 'Branding and logo application'
    }
    for check in session.get('ui_checks', []):
        if check in ui_mapping: ui_reqs.append(ui_mapping[check])
    for custom in session.get('custom_ui', []):
        ui_reqs.append(f"Custom Requirement: {custom}")

    browser = session.get('browser', 'Chrome')
    resolution = session.get('resolution', '390x844')

    # Try to load the most recent run results
    if os.path.exists(RUNS_DIR):
        run_dirs = [d for d in os.listdir(RUNS_DIR) if os.path.isdir(os.path.join(RUNS_DIR, d))]
        if run_dirs:
            latest_run = sorted(run_dirs)[-1]
            results_path = os.path.join(RUNS_DIR, latest_run, "results.json")
            
            if os.path.exists(results_path):
                try:
                    with open(results_path, 'r') as f:
                        agent_data = json.load(f)
                    
                    results_data = process_agent_results(agent_data)
                    results_data['run_id'] = latest_run
                    
                    return render_template('page3.html', results=results_data)
                except Exception as e:
                    print(f"Error loading results: {e}")

    # Fallback: Generate test results if no agent data available
    results_data = generate_test_results(url, test_date, device, browser, resolution, tester_level, language, ux_requirements=ux_reqs, ui_requirements=ui_reqs, custom_mission=session.get('custom_objective'))
    
    # Save to history
    history_entry = {
        'run_id': results_data.get('run_id'),
        'url': url,
        'date': test_date,
        'score': results_data['overall_score'],
        'device': device,
        'total_tests': results_data['total_tests'],
        'passed_tests': results_data['passed_tests']
    }
    save_history(history_entry)
    
    return render_template('page3.html', results=results_data)

@app.route('/history/<run_id>')
def view_history(run_id):
    """View details of a past run"""
    run_dir = os.path.join(RUNS_DIR, run_id)
    results_path = os.path.join(run_dir, "results.json")
    
    if not os.path.exists(results_path):
        return "Run not found", 404
        
    try:
        with open(results_path, 'r') as f:
            agent_data = json.load(f)
        
        # Process results using shared logic
        results_data = process_agent_results(agent_data)
        results_data['run_id'] = run_id
        
        return render_template('page3.html', results=results_data)
    except Exception as e:
        return f"Error loading run: {e}", 500

def generate_test_results(url, test_date, device, browser, resolution, tester_level, language, ux_requirements=None, ui_requirements=None, custom_mission=None):
    """Generate fallback test results (used when agent is not available)"""
    # This is a simplified version - your original generate_test_results is much more detailed
    
    overall_score = random.randint(65, 95)
    
    # Generate some mock data
    ux_flows = [
        {'scenario': 'Sign-up flow', 'expected': 'User completes registration', 'actual': 'Flow works', 'status': 'pass'}
    ]
    
    ui_consistency = [
        {'item': 'Color usage', 'status': 'pass', 'notes': 'Consistent'},
        {'item': 'Typography', 'status': 'pass', 'notes': 'Good'},
    ]
    
    accessibility_items = [
        {'item': 'Color contrast (WCAG AA)', 'checked': True},
        {'item': 'Text readable at 200% zoom', 'checked': True},
    ]
    
    responsiveness = [
        {'device': 'Mobile', 'percentage': overall_score, 'issues': 'None'}
    ]
    
    test_scope = [
        {'name': 'Layout & visual consistency', 'checked': True},
        {'name': 'Responsiveness', 'checked': True},
    ]
    
    interactions = [
        {'element': 'Buttons', 'expected': 'Hover/Active states', 'result': 'pass'}
    ]
    
    issues = []
    
    total_tests = 10
    passed_tests = 8
    failed_tests = 1
    warning_tests = 1
    
    def get_grade(score):
        if score >= 90: return 'A'
        elif score >= 80: return 'B'
        elif score >= 70: return 'C'
        elif score >= 60: return 'D'
        else: return 'F'
    
    return {
        'url': url,
        'test_date': test_date,
        'overall_score': overall_score,
        'grade': get_grade(overall_score),
        'device': device,
        'resolution': resolution,
        'browser': browser,
        'tester_level': tester_level,
        'language': language,
        'total_tests': total_tests,
        'passed_tests': passed_tests,
        'failed_tests': failed_tests,
        'warning_tests': warning_tests,
        'ux_flows': ux_flows,
        'responsiveness': responsiveness,
        'test_scope': test_scope,
        'ui_consistency': ui_consistency,
        'accessibility': accessibility_items,
        'interactions': interactions,
        'issues': issues,
        'ui_quality': 4.0,
        'ux_quality': 4.0,
        'model_thoughts': "Test completed successfully.",
        'recommendations': []
    }

def process_agent_results(agent_data):
    """Process raw agent JSON into dashboard format"""
    summary = agent_data.get('summary', {})
    overall_assessment = agent_data.get('overall_assessment', {})
    report_info = agent_data.get('report_info', {})
    
    level_mapping = {
        'VERY_INEXPERIENCED': 'Retired Librarian (Very Low Tech)',
        'AVERAGE': 'Retail Manager (Average Tech)',
        'TECH_SAVVY': 'Software Engineer (High Tech)'
    }
    
    tester_level = report_info.get('tester_profile', 'Unknown')
    
    data = {
        'url': report_info.get('url', 'Unknown'),
        'test_date': report_info.get('test_date', 'Unknown'),
        'device': report_info.get('environment', 'Unknown'),
        'browser': report_info.get('browser', 'Unknown'),
        'resolution': report_info.get('resolution', 'Unknown'),
        'tester_level': level_mapping.get(tester_level, tester_level),
        'language': report_info.get('language', 'Unknown'),
        'mission_goal': report_info.get('mission_goal', 'Standard Sign-up Flow'),
        'tester_description': report_info.get('tester_description', ''),
        'overall_score': summary.get('overall_score', 0),
        'grade': summary.get('grade', 'F'),
        'passed_tests': summary.get('passed_tests', 0),
        'failed_tests': summary.get('failed_tests', 0),
        'warning_tests': summary.get('warning_tests', 0),
        'total_tests': summary.get('total_tests', 0),
        'ux_flows': agent_data.get('ux_flows', []),
        'responsiveness': agent_data.get('responsiveness', []),
        'ui_consistency': agent_data.get('ui_consistency', []),
        'accessibility': agent_data.get('accessibility', []),
        'interactions': agent_data.get('interactions', []),
        'issues': agent_data.get('issues', []),
        'ui_quality': overall_assessment.get('ui_quality', 0),
        'ux_quality': overall_assessment.get('ux_quality', 0),
        'model_thoughts': overall_assessment.get('model_thoughts', ''),
        'recommendations': agent_data.get('recommendations', []),
        'test_scope': agent_data.get('test_scope', [])
    }
    return data

def get_grade(score):
    """Get letter grade from score"""
    if score >= 90: return 'A'
    elif score >= 80: return 'B'
    elif score >= 70: return 'C'
    elif score >= 60: return 'D'
    else: return 'F'

@app.route('/view-pdf')
def view_pdf():
    """Serve the latest PDF report"""
    # Find the latest run directory in RUNS_DIR
    if os.path.exists(RUNS_DIR):
        run_dirs = [d for d in os.listdir(RUNS_DIR) if os.path.isdir(os.path.join(RUNS_DIR, d))]
        if run_dirs:
            latest_run = sorted(run_dirs)[-1]  # Get most recent timestamp
            pdf_path = os.path.join(RUNS_DIR, latest_run, "report.pdf")
            
            if os.path.exists(pdf_path):
                from flask import send_file
                return send_file(pdf_path, mimetype='application/pdf')
    
    return "PDF report not found", 404

@app.route('/view-pdf/<run_id>')
def view_pdf_with_id(run_id):
    """Serve PDF report for specific run"""
    run_dir = os.path.join(RUNS_DIR, run_id)
    pdf_path = os.path.join(run_dir, "report.pdf")
    
    if os.path.exists(pdf_path):
        from flask import send_file
        return send_file(pdf_path, mimetype='application/pdf')
    
    return "PDF report not found", 404

@app.route('/get-recording')
def get_recording():
    """Serve the latest Playwright recording"""
    if os.path.exists(RUNS_DIR):
        run_dirs = [d for d in os.listdir(RUNS_DIR) if os.path.isdir(os.path.join(RUNS_DIR, d))]
        if run_dirs:
            latest_run = sorted(run_dirs)[-1]
            latest_run_path = os.path.join(RUNS_DIR, latest_run)
            
            # Check for standard recording.webm first
            std_path = os.path.join(latest_run_path, "recording.webm")
            if os.path.exists(std_path):
                return send_file(std_path, mimetype='video/webm')
            
            # Fallback: Find any .webm files in the run directory
            recordings = [f for f in os.listdir(latest_run_path) if f.endswith('.webm')]
            if recordings:
                # Playwright uses random hashes, so just take the last one (usually only one)
                latest_recording = sorted(recordings)[-1]
                recording_path = os.path.join(latest_run_path, latest_recording)
                return send_file(recording_path, mimetype='video/webm')
    
    return "Recording not found", 404

@app.route('/get-recording/<run_id>')
def get_recording_with_id(run_id):
    """Serve recording for specific run"""
    run_dir = os.path.join(RUNS_DIR, run_id)
    
    # Check for standard recording.webm first
    std_path = os.path.join(run_dir, "recording.webm")
    if os.path.exists(std_path):
        return send_file(std_path, mimetype='video/webm')
    
    # Fallback
    if os.path.exists(run_dir):
        recordings = [f for f in os.listdir(run_dir) if f.endswith('.webm') or f.endswith('.mp4')]
        if recordings:
            recording = sorted(recordings)[-1]
            mimetype = 'video/mp4' if recording.endswith('.mp4') else 'video/webm'
            return send_file(os.path.join(run_dir, recording), mimetype=mimetype)
            
    return "Recording not found", 404

@app.route('/reset')
def reset():
    """Clear session and start over"""
    session.clear()
    return redirect(url_for('index'))

if __name__ == '__main__':
    app.run(debug=False, host='0.0.0.0', port=5000, threaded=True)