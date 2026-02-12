from flask import Flask, render_template, request, redirect, url_for, session, make_response
import os
import sys
from datetime import datetime
import json
import random
import threading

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

    # Generate comprehensive test results
    results_data = generate_test_results(url, test_date, device, browser, resolution, tester_level, language, ux_requirements=ux_reqs, ui_requirements=ui_reqs)
    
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

def generate_test_results(url, test_date, device, browser, resolution, tester_level, language, ux_requirements=None, ui_requirements=None):
    # Try to call agent microservice via HTTP
    profile_mapping = {
        'VERY_INEXPERIENCED': 'VERY_INEXPERIENCED',
        'AVERAGE': 'AVERAGE',
        'TECH_SAVVY': 'TECH_SAVVY'
    }
    agent_profile = profile_mapping.get(tester_level, 'AVERAGE')
    
    # Try to run agent directly (no HTTP needed)
    if AGENT_AVAILABLE:
        try:
            print(f"Running agent directly: URL={url}, Profile={agent_profile}, Device={device}, Browser={browser}")
            
            # Initialize Playwright bridge
            # Initialize Playwright bridge
            global BRIDGE
            from agent_ui_rater_internvl import PlaywrightBridge, REPORT_BUFFER, SCREENSHOT_LIST, REPORT_TIMESTAMP
            import agent_ui_rater_internvl as agent_module
            
            # Reset globals and setup run directory
            agent_module.REPORT_BUFFER = []
            agent_module.SCREENSHOT_LIST = []
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            agent_module.REPORT_TIMESTAMP = timestamp
            
            # Create specific run directory
            run_dir = os.path.join(RUNS_DIR, timestamp)
            if not os.path.exists(run_dir):
                os.makedirs(run_dir)
            
            # Set global CURRENT_RUN_DIR so agent tool know where to save
            agent_module.CURRENT_RUN_DIR = run_dir
            
            # Create skeleton results.json in run dir
            skeleton = {
                "report_info": {
                    "url": url,
                    "test_date": test_date,
                    "environment": device,
                    "browser": browser,
                    "resolution": resolution,
                    "tester_profile": tester_level,
                    "language": language
                },
                "summary": {"overall_score": 0, "total_tests": 0, "passed_tests": 0, "failed_tests": 0, "warning_tests": 0, "grade": "F"},
                "ux_flows": [], "ui_consistency": [], "accessibility": [], "interactions": [], "responsiveness": [], "issues": [],
                "overall_assessment": {"ui_quality": 0, "ux_quality": 0, "model_thoughts": ""}
            }
            
            results_path = os.path.join(run_dir, "results.json")
            with open(results_path, "w") as f:
                json.dump(skeleton, f, indent=4)
            
            # Initialize bridge and run agent
            # Pass run_dir as record_video_dir so playwright saves video there
            agent_module.BRIDGE = PlaywrightBridge(target_url=url, device_name=device, browser_type=browser, resolution=resolution, record_video_dir=run_dir)
            
            # Run agent in current thread (blocking)
            run_agent(agent_profile, target_url=url, language=language, ux_requirements=ux_requirements, ui_requirements=ui_requirements, device_name=device, browser_type=browser, resolution=resolution)
            
            # Cleanup
            if agent_module.BRIDGE:
                agent_module.BRIDGE.shutdown()
            
            # Rename video recording to standard name
            try:
                # Find any .webm file that isn't already named recording.webm
                if os.path.exists(run_dir):
                    video_files = [f for f in os.listdir(run_dir) if f.endswith('.webm') and f != 'recording.webm']
                    if video_files:
                        # Take the latest one if multiple (unlikely)
                        latest_video = sorted(video_files)[-1]
                        old_path = os.path.join(run_dir, latest_video)
                        new_path = os.path.join(run_dir, "recording.webm")
                        os.rename(old_path, new_path)
                        print(f"Renamed recording to: {new_path}")
            except Exception as e:
                print(f"Error renaming recording: {e}")
            
            # Load results from run directory
            if os.path.exists(results_path):
                with open(results_path, "r") as f:
                    agent_data = json.load(f)
                
                # Process results
                data = process_agent_results(agent_data)
                data['run_id'] = timestamp
                return data
                
        except Exception as e:
            print(f"Direct agent call failed: {e}. Falling back to random generation.")
            import traceback
            traceback.print_exc()

    """Generate realistic test results based on device (Fallback)"""
    
    # Device-specific settings
    device_specs = {
        'Mobile': {'resolution': '375x667', 'browser': 'Safari Mobile'},
        'Tablet': {'resolution': '768x1024', 'browser': 'Chrome Tablet'},
        'Desktop': {'resolution': '1920x1080', 'browser': 'Chrome'}
    }
    
    specs = device_specs.get(device, device_specs['Desktop'])
    
    # Generate overall score
    base_score = random.randint(70, 95)
    if device == 'Mobile':
        overall_score = base_score - random.randint(0, 5)
    else:
        overall_score = base_score
    
    # Get selected flows from session
    selected_flows = session.get('ux_flows', ['signup', 'login'])
    custom_flows = session.get('custom_flows', [])
    
    # UX Flow results - start with selected standard flows
    ux_flows = []
    
    if 'signup' in selected_flows:
        ux_flows.append({
            'scenario': 'Sign up flow',
            'expected': 'Smooth registration process',
            'actual': 'Working as expected',
            'status': 'pass'
        })
    
    if 'login' in selected_flows:
        ux_flows.append({
            'scenario': 'Login flow',
            'expected': 'Quick authentication',
            'actual': 'Minor delay (2s)' if device == 'Mobile' else 'Fast and responsive',
            'status': 'warning' if device == 'Mobile' else 'pass'
        })
    
    # Add custom flows with random status
    for custom_flow in custom_flows:
        ux_flows.append({
            'scenario': custom_flow['name'],
            'expected': custom_flow['description'],
            'actual': random.choice(['Working correctly', 'Minor issues found', 'Needs improvement']),
            'status': random.choice(['pass', 'pass', 'warning', 'fail'])
        })
    
    # Responsiveness results
    responsiveness = [
        {'device': 'Mobile (375x667)', 'percentage': random.randint(85, 98), 'issues': 'Minor spacing issue'},
        {'device': 'Tablet (768x1024)', 'percentage': random.randint(80, 95), 'issues': 'Grid adapts well'},
        {'device': 'Desktop (1920x1080)', 'percentage': random.randint(75, 92), 'issues': 'Some max-width needed'}
    ]
    
    # Test scope
    test_scope = [
        {'name': 'Layout & visual consistency', 'checked': True},
        {'name': 'Responsiveness', 'checked': True},
        {'name': 'Accessibility', 'checked': random.choice([True, False])},
        {'name': 'Navigation & user flow', 'checked': True},
        {'name': 'Micro-interactions & animations', 'checked': True},
        {'name': 'Error states & empty states', 'checked': random.choice([True, False])}
    ]
    
    # Get selected UI checks from session
    selected_ui = session.get('ui_checks', ['color', 'typography', 'spacing', 'icons', 'branding'])
    custom_ui = session.get('custom_ui', [])
    
    # UI Consistency - start with selected standard checks
    ui_consistency = []
    
    ui_check_mapping = {
        'color': {'item': 'Color usage matches design', 'notes': 'Matches design system'},
        'typography': {'item': 'Typography consistent', 'notes': 'Consistent font weights'},
        'spacing': {'item': 'Spacing & alignment correct', 
                    'notes': random.choice(['Header misaligned 2px', 'Perfect alignment'])},
        'icons': {'item': 'Icons & imagery consistent', 'notes': 'All assets loaded'},
        'branding': {'item': 'Branding applied correctly', 'notes': 'Logo correct'}
    }
    
    for check in selected_ui:
        if check in ui_check_mapping:
            check_data = ui_check_mapping[check]
            status = 'fail' if check == 'spacing' and 'misaligned' in check_data['notes'] else 'pass'
            ui_consistency.append({
                'item': check_data['item'],
                'status': status,
                'notes': check_data['notes']
            })
    
    # Add custom UI requirements
    for custom_requirement in custom_ui:
        ui_consistency.append({
            'item': custom_requirement,
            'status': random.choice(['pass', 'pass', 'warning', 'fail']),
            'notes': random.choice(['Implemented correctly', 'Minor inconsistencies', 'Needs attention'])
        })
    
    # Accessibility
    accessibility_items = [
        {'item': 'Color contrast acceptable (WCAG AA)', 'checked': True},
        {'item': 'Text readable at 200% zoom', 'checked': True},
        {'item': 'Keyboard navigation works', 'checked': True},
        {'item': 'Focus states visible', 'checked': random.choice([True, False])},
        {'item': 'Screen reader labels present', 'checked': random.choice([True, False])}
    ]
    
    # Interaction & Feedback
    interactions = [
        {'element': 'Buttons', 'expected': 'Hover/Active/Disabled', 'result': 'pass'},
        {'element': 'Forms', 'expected': 'Validation & errors', 'result': 'pass'},
        {'element': 'Loaders', 'expected': 'Clear indicators', 'result': random.choice(['warning', 'pass'])},
        {'element': 'Animations', 'expected': 'Smooth & meaningful', 'result': 'pass'}
    ]
    
    # Issues
    issues = []
    if random.random() > 0.3:
        issues.append({
            'id': 'UX-01', 'type': 'UX', 'severity': 'high',
            'description': 'Payment gateway timeout during checkout',
            'steps': 'Cart → Checkout → Payment → Submit'
        })
    
    if device == 'Mobile' and random.random() > 0.4:
        issues.append({
            'id': 'UI-02', 'type': 'UI', 'severity': 'medium',
            'description': 'Header logo misaligned on mobile',
            'steps': 'Resize to 375x667 → Check header'
        })
    
    if random.random() > 0.5:
        issues.append({
            'id': 'UX-03', 'type': 'Accessibility', 'severity': 'low',
            'description': 'Loading spinner contrast low',
            'steps': 'Trigger loading → Check contrast'
        })
    
    # Calculate totals
    total_tests = len(ux_flows) + len(ui_consistency) + len(interactions)
    passed_tests = sum(1 for f in ux_flows if f['status'] == 'pass')
    passed_tests += sum(1 for u in ui_consistency if u['status'] == 'pass')
    passed_tests += sum(1 for i in interactions if i['result'] == 'pass')
    
    failed_tests = sum(1 for f in ux_flows if f['status'] == 'fail')
    failed_tests += sum(1 for u in ui_consistency if u['status'] == 'fail')
    failed_tests += sum(1 for i in interactions if i['result'] == 'fail')
    
    warning_tests = sum(1 for f in ux_flows if f['status'] == 'warning')
    warning_tests += sum(1 for u in ui_consistency if u['status'] == 'warning')
    warning_tests += sum(1 for i in interactions if i['result'] == 'warning')
    
    # Overall assessment
    ui_quality = round(random.uniform(3.5, 5.0), 1)
    ux_quality = round(random.uniform(3.8, 5.0), 1)
    
    return {
        'url': url,
        'test_date': test_date,
        'overall_score': overall_score,
        'grade': get_grade(overall_score),
        'device': device,
        'resolution': specs['resolution'],
        'browser': specs['browser'],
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
        'ui_quality': ui_quality,
        'ux_quality': ux_quality,
        'model_thoughts': "This is a fallback generated result because the agent was not available or failed.",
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
        'recommendations': agent_data.get('recommendations', [])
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
                from flask import send_file
                return send_file(std_path, mimetype='video/webm')
            
            # Fallback: Find any .webm files in the run directory
            recordings = [f for f in os.listdir(latest_run_path) if f.endswith('.webm')]
            if recordings:
                # Playwright uses random hashes, so just take the last one (usually only one)
                latest_recording = sorted(recordings)[-1]
                recording_path = os.path.join(latest_run_path, latest_recording)
                from flask import send_file
                return send_file(recording_path, mimetype='video/webm')
    
    return "Recording not found", 404

@app.route('/get-recording/<run_id>')
def get_recording_with_id(run_id):
    """Serve recording for specific run"""
    run_dir = os.path.join(RUNS_DIR, run_id)
    
    # Check for standard recording.webm first
    std_path = os.path.join(run_dir, "recording.webm")
    if os.path.exists(std_path):
        from flask import send_file
        return send_file(std_path, mimetype='video/webm')
    
    # Fallback
    if os.path.exists(run_dir):
        recordings = [f for f in os.listdir(run_dir) if f.endswith('.webm')]
        if recordings:
            recording = sorted(recordings)[-1]
            return send_file(os.path.join(run_dir, recording), mimetype='video/webm')
            
    return "Recording not found", 404

@app.route('/reset')
def reset():
    """Clear session and start over"""
    session.clear()
    return redirect(url_for('index'))

if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=5000)