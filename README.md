# QBBot: Human-like AI UI/UX Inspector

![banner](https://github.com/user-attachments/assets/78f120d7-bcc8-4b80-a267-d939871200f2)

QBBot is an advanced AI-powered Quality Assurance automation agent designed to evaluate web applications with human-like reasoning. It goes beyond functional testing by assessing User Experience (UX), User Interface (UI) consistency, Accessibility, and Responsiveness.

---

## Overview

QBBot simulates real user behavior to test critical flows such as Sign-up or Login. It employs a sophisticated DOM-First and Vision-Backup strategy:

1.  **DOM Analysis**: Uses Playwright to extract a semantic map of interactive elements.
2.  **Vision Reasoning**: Utilizes InternVL2-1B (Local VLM) to visually perceive the layout, identify aesthetic issues, and verify the visible interface.
3.  **LLM Orchestration**: Powered by OpenRouter (StepFun-3.5-Flash) to make strategic decisions, handle complex workflows, and generate professional reports.

---

## Demo

![QBBot Demo](assets/error_demo.gif)

---

## Key Features

-   **Intelligent Navigation**: Autonomous decision-making using LLMs to complete complex multi-step flows.
-   **Visual Auditing**: Local VLM (InternVL2) integration for layout and aesthetic critique.
-   **Multi-Device Support**: Built-in emulation for Mobile (iPhone 12), Tablet, and Desktop.
-   **Professional Reporting**: 
    -   **Markdown and PDF**: Detailed audits with screenshots and UX scores.
    -   **Structured JSON**: Programmatic results for CI/CD integration.
    -   **Real-time Dashboard**: A Flask-based UI to configure tests and monitor logs in real-time.
-   **Automated Verification**: Integrated Mail.tm support to handle email registration and verification links.
-   **Enterprise Integration**: Automatic ClickUp ticket creation for fatal server errors detected during testing.
-   **Human-like Interaction**: Realistic typing speeds, natural mouse movements, and anti-bot measures.

---

## Project Architecture

```mermaid
graph TD
    A[Flask Web UI] -->|Trigger| B[Agent]
    API[FastAPI / API] -->|Trigger| B
    B --> C[Playwright Bridge]
    B --> D[VLM Loader - InternVL2]
    B --> E[LLM Loader - OpenRouter]
    C -->|Screenshots| D
    C -->|DOM Data| B
    B -->|Tool Calls| F[Tools Module]
    F -->|Mail API| G[Temp Mail]
    F -->|Report Gen| H[PDF/JSON/MD]
    F -->|Bug Tracking| I[ClickUp API]
```

---

## Project Structure

-   `agent_ui_rater_internvl.py`: Main entry point and orchestration logic.
-   `scripts/`: Modularized core components.
    -   `utils.py`: Shared state, constants, and profiles.
    -   `vlm_loader.py`: Local VLM (InternVL2) management.
    -   `llm_loader.py`: LLM API integration.
    -   `playwright_bridge.py`: Browser automation and stealth.
    -   `tools.py`: Agent tool definitions.
-   `front-end/`: Flask web application for the dashboard.
-   `runs/`: Directory where test results and screenshots are stored.

---

## Installation

### Prerequisites
- Python 3.10+
- CUDA-compatible GPU (Recommended for local VLM performance)

### 1. Clone and Setup
```bash
git clone https://github.com/Shadowpasha/deriv_hackathon.git
cd deriv_hackathon
pip install -r requirements.txt
playwright install chromium
```

### 2. Environment Variables
Create a `.env` file in the root directory:
```env
OPENROUTER_API_KEY=your_key_here
REASONER_MODEL_ID=stepfun/step-3.5-flash:free
```

---

## Running the Application

### Linux / macOS
```bash
./run.sh
```

### Windows
```bash
run.bat
```

Open **http://localhost:5000** in your browser once the server has started.

---

## Contact and Credits

Developed by **Mokhtar Ouardi** and **Anas Aburaya** for the Deriv Hackathon.

- **Mokhtar Ouardi**: [GitHub](https://github.com/MokhtarOuardi) | [Email](mailto:m.ouardi@graduate.utm.my)
- **Anas Aburaya**: [GitHub](https://github.com/Shadowpasha) | [Email](mailto:ameranas1923@gmail.com)

---
© 2026 QBBot Team. All rights reserved.
