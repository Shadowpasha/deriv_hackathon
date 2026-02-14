from flask import Flask, send_from_directory
import os

app = Flask(__name__)

# The directory containing the HTML and the assets
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

@app.route('/')
def index():
    return send_from_directory(BASE_DIR, 'Log in _ Deriv.html')

@app.route('/Log in _ Deriv_files/<path:filename>')
def serve_static(filename):
    return send_from_directory(os.path.join(BASE_DIR, 'Log in _ Deriv_files'), filename)

@app.route('/reports/<path:filename>')
def serve_reports(filename):
    # Find the latest run directory
    runs_dir = os.path.join(os.path.dirname(BASE_DIR), 'runs')
    if not os.path.exists(runs_dir):
        return "Runs directory not found", 404
    
    # Get latest run (by name/date)
    runs = sorted([d for d in os.listdir(runs_dir) if os.path.isdir(os.path.join(runs_dir, d))])
    if not runs:
        return "No runs found", 404
        
    latest_run = runs[-1]
    
    # Try finding the file in reports/ subdirectory first
    report_dir = os.path.join(runs_dir, latest_run, 'reports')
    if os.path.exists(os.path.join(report_dir, filename)):
        return send_from_directory(report_dir, filename)
        
    # Fallback: check run root (some older runs or failed saves might be here)
    run_root = os.path.join(runs_dir, latest_run)
    if os.path.exists(os.path.join(run_root, filename)):
        return send_from_directory(run_root, filename)

    return "File not found", 404

@app.route('/results.json')
def serve_results():
    # Find the latest run directory
    runs_dir = os.path.join(os.path.dirname(BASE_DIR), 'runs')
    if not os.path.exists(runs_dir):
        return "Runs directory not found", 404
    
    # Get latest run (by name/date)
    runs = sorted([d for d in os.listdir(runs_dir) if os.path.isdir(os.path.join(runs_dir, d))])
    if not runs:
        return "No runs found", 404
        
    latest_run = runs[-1]
    report_path = os.path.join(runs_dir, latest_run, 'reports', 'results.json')
    
    # Fallback to root results.json if run-specific one is missing/empty
    root_results = os.path.join(os.path.dirname(BASE_DIR), 'results.json')
    if not os.path.exists(report_path) or os.path.getsize(report_path) < 10:
         return send_from_directory(os.path.dirname(BASE_DIR), 'results.json')

    return send_from_directory(os.path.join(runs_dir, latest_run, 'reports'), 'results.json')

if __name__ == '__main__':
    print("Error Page Server starting...")
    print("Access it at: http://localhost:5005")
    app.run(debug=True, host='0.0.0.0', port=5005)
