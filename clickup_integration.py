import os
import json
import requests
from typing import Optional, Dict, Any
from datetime import datetime
import base64


class ClickUpClient:
    
    def __init__(self, api_key: Optional[str] = None, list_id: Optional[str] = None, dry_run: bool = False):
        self.api_key = api_key or os.getenv('CLICKUP_API_KEY')
        self.list_id = list_id or os.getenv('CLICKUP_LIST_ID')
        self.dry_run = dry_run or os.getenv('CLICKUP_DRY_RUN', 'false').lower() == 'true'
        self.base_url = "https://api.clickup.com/api/v2"
        
        if not self.dry_run and not self.api_key:
            print("WARNING: CLICKUP_API_KEY not set. Running in dry-run mode.")
            self.dry_run = True
        
        if not self.dry_run and not self.list_id:
            print("WARNING: CLICKUP_LIST_ID not set. Running in dry-run mode.")
            self.dry_run = True
    
    def _get_headers(self) -> Dict[str, str]:
        """Get API request headers."""
        return {
            "Authorization": self.api_key,
            "Content-Type": "application/json"
        }
    
    def create_task(
        self,
        name: str,
        description: str = "",
        priority: Optional[int] = None,
        tags: Optional[list] = None,
        status: Optional[str] = None,
        screenshot_path: Optional[str] = None
    ) -> Optional[str]:
        if self.dry_run:
            return self._dry_run_create_task(name, description, priority, tags, status, screenshot_path)
        
        try:
            task_data = {
                "name": name,
                "description": description,
                "markdown_description": description
            }
            
            if priority:
                task_data["priority"] = priority
            
            if tags:
                task_data["tags"] = tags
            
            url = f"{self.base_url}/list/{self.list_id}/task"
            response = requests.post(
                url,
                headers=self._get_headers(),
                json=task_data,
                timeout=30
            )
            response.raise_for_status()
            
            task_result = response.json()
            task_id = task_result.get('id')
            task_url = task_result.get('url')
            
            print(f"ClickUp ticket created: {task_url}")
            
            if screenshot_path and os.path.exists(screenshot_path):
                self.attach_screenshot(task_id, screenshot_path)
            
            return task_url
            
        except requests.exceptions.RequestException as e:
            print(f"Error creating ClickUp task: {e}")
            if hasattr(e, 'response') and e.response is not None:
                try:
                    error_detail = e.response.json()
                    print(f"   Details: {error_detail}")
                except:
                    print(f"   Response: {e.response.text}")
            return None
        except Exception as e:
            print(f"Unexpected error creating ClickUp task: {e}")
            return None
    
    def attach_screenshot(self, task_id: str, screenshot_path: str) -> bool:
        if self.dry_run:
            print(f"[DRY RUN] Would attach screenshot: {screenshot_path}")
            return True
        
        try:
            if not os.path.exists(screenshot_path):
                print(f"Screenshot not found: {screenshot_path}")
                return False
            
            url = f"{self.base_url}/task/{task_id}/attachment"
            
            with open(screenshot_path, 'rb') as f:
                files = {'attachment': (os.path.basename(screenshot_path), f)}
                headers = {"Authorization": self.api_key}
                
                response = requests.post(
                    url,
                    headers=headers,
                    files=files,
                    timeout=60
                )
                response.raise_for_status()
            
            print(f"Screenshot attached: {os.path.basename(screenshot_path)}")
            return True
            
        except Exception as e:
            print(f"Error attaching screenshot: {e}")
            return False
    
    def _dry_run_create_task(
        self,
        name: str,
        description: str,
        priority: Optional[int],
        tags: Optional[list],
        status: Optional[str],
        screenshot_path: Optional[str]
    ) -> str:
        print("\n" + "="*60)
        print("DRY RUN MODE - ClickUp Ticket Preview")
        print("="*60)
        print(f"Title: {name}")
        print(f"Priority: {priority or 'Not set'}")
        print(f"Tags: {', '.join(tags) if tags else 'None'}")
        print(f"Status: {status or 'Default'}")
        print(f"\nDescription:\n{description}")
        if screenshot_path:
            print(f"\nScreenshot to attach: {screenshot_path}")
            print(f"Screenshot exists: {os.path.exists(screenshot_path) if screenshot_path else False}")
        print("="*60 + "\n")
        
        return f"https://app.clickup.com/t/DRY_RUN_{datetime.now().strftime('%Y%m%d%H%M%S')}"


def generate_ticket_description(
    issue_summary: str,
    issue_type: str = "Bug",
    severity: str = "Medium",
    context: str = "",
    url: str = "",
    screenshot_description: str = "",
    llm_function: Optional[callable] = None
) -> str:
    if llm_function:
        try:
            prompt = f"""Generate a detailed bug report for a ClickUp ticket based on this information:

Issue Type: {issue_type}
Severity: {severity}
Summary: {issue_summary}
URL: {url}
Context: {context}
Screenshot Shows: {screenshot_description}

Create a professional, structured bug report in markdown format with these sections:
1. Summary - Brief overview
2. Issue Details - What happened
3. Expected Behavior - What should happen
4. Actual Behavior - What actually happened
5. Steps to Reproduce (if applicable)
6. Technical Details - Any relevant technical information
7. Impact - How this affects users

Keep it concise but detailed enough for a developer to understand and fix."""

            llm_description = llm_function(prompt)
            return llm_description
        except Exception as e:
            print(f"LLM generation failed: {e}. Using template.")
    
    description = f"""##Issue Summary
{issue_summary}

## Details
- **Type**: {issue_type}
- **Severity**: {severity}
- **Detected**: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
"""
    
    if url:
        description += f"- **URL**: {url}\n"
    
    if context:
        description += f"\n## Context\n{context}\n"
    
    description += "\n## Screenshot\n"
    if screenshot_description:
        description += f"{screenshot_description}\n\n"
    description += "See attached screenshot for visual details.\n"
    
    description += "\n## Next Steps\n"
    description += "- [ ] Investigate root cause\n"
    description += "- [ ] Implement fix\n"
    description += "- [ ] Test resolution\n"
    description += "- [ ] Deploy to production\n"
    
    return description


if __name__ == "__main__":
    print("Testing ClickUp Integration Module\n")
    
    client = ClickUpClient()
    
    description = generate_ticket_description(
        issue_summary="Login button returns 500 Internal Server Error",
        issue_type="Server Error",
        severity="High",
        context="Detected during automated UI testing of signup flow",
        url="https://example.com/signup",
        screenshot_description="Screenshot shows error message displayed to user"
    )
    
    ticket_url = client.create_task(
        name="🐛 Login Button - 500 Error",
        description=description,
        priority=1,  
        tags=["automated-testing", "bug", "high-priority"],
        screenshot_path=None 
    )
    
    if ticket_url:
        print(f"\nest completed successfully!")
        print(f"Ticket URL: {ticket_url}")
    else:
        print("\nTest failed or running in dry-run mode")
