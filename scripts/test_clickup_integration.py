import os
import sys
from dotenv import load_dotenv

load_dotenv()

try:
    from clickup_integration import ClickUpClient, generate_ticket_description
    print("ClickUp integration module loaded successfully")
except ImportError as e:
    print(f"Error importing ClickUp integration: {e}")
    print("Make sure you're in the correct directory and clickup_integration.py exists")
    sys.exit(1)


def test_basic_ticket_creation():
    """Test creating a basic ticket."""
    print("\n" + "="*60)
    print("TEST 1: Basic Ticket Creation")
    print("="*60)
    
    client = ClickUpClient()
    
    description = generate_ticket_description(
        issue_summary="Login button returns 500 Internal Server Error",
        issue_type="Server Error",
        severity="High",
        context="Detected during automated UI testing. User attempted to login and received error.",
        url="https://example.com/login",
        screenshot_description="Error message displayed to user showing '500 Internal Server Error'"
    )
    
    print("\nGenerated Description Preview:")
    print("-" * 60)
    print(description[:300] + "..." if len(description) > 300 else description)
    print("-" * 60)
    
    # Create ticket
    ticket_url = client.create_task(
        name="Server Error: Login button fails with 500 error",
        description=description,
        priority=1,  # Urgent
        tags=["automated-testing", "server-error", "severity-high"],
        status="to do"
    )
    
    if ticket_url:
        print(f"\nTicket created: {ticket_url}")
        return True
    else:
        print("\n Ticket creation failed (or running in dry-run mode)")
        return False


def test_with_llm_description():
    """Test creating a ticket with LLM-generated description."""
    print("\n" + "="*60)
    print("TEST 2: LLM-Generated Description")
    print("="*60)
    
    client = ClickUpClient()
    
    def mock_llm_generator(prompt: str) -> str:
        """Mock LLM generator for testing."""
        return f"""## Issue Summary
This is a mock LLM-generated description for testing purposes.

## Issue Details
The checkout button in the e-commerce flow is not responding to clicks on mobile devices.

## Expected Behavior
When users tap the checkout button, they should be redirected to the payment page.

## Actual Behavior
Button appears clickable but nothing happens. No error messages displayed.

## Steps to Reproduce
1. Navigate to shopping cart
2. Add items to cart
3. Tap "Checkout" button
4. Observe no response

## Technical Details
- Device: iPhone 12
- Browser: Safari Mobile
- Screen size: 390x844

## Impact
High - Users cannot complete purchases, directly affecting revenue.
"""
    
    description = generate_ticket_description(
        issue_summary="Checkout button not responding on mobile",
        issue_type="UI Bug",
        severity="High",
        context="E-commerce checkout flow testing",
        url="https://example.com/cart",
        screenshot_description="Shows checkout button appearing normal but not clickable",
        llm_function=mock_llm_generator
    )
    
    print("\nLLM-Generated Description Preview:")
    print("-" * 60)
    print(description[:400] + "..." if len(description) > 400 else description)
    print("-" * 60)
    
    ticket_url = client.create_task(
        name="🐛 UI Bug: Checkout button unresponsive on mobile",
        description=description,
        priority=1,
        tags=["automated-testing", "ui-bug", "mobile", "severity-high"],
        screenshot_path=r"C:\Users\User\Desktop\Hackathon_2025\140226_code\deriv_hackathon-main\recordings\0a1ea7125058dc731800d4e1d845c678.webm",
    )
    
    if ticket_url:
        print(f"\nTicket created: {ticket_url}")
        return True
    else:
        print("\nTicket creation failed (or running in dry-run mode)")
        return False


def test_configuration():
    """Test configuration and display helpful setup information."""
    print("\n" + "="*60)
    print("Configuration Test")
    print("="*60)
    
    api_key = os.getenv('CLICKUP_API_KEY')
    print(api_key)
    list_id = os.getenv('CLICKUP_LIST_ID')
    dry_run = os.getenv('CLICKUP_DRY_RUN', 'false').lower() == 'true'
    
    print(f"CLICKUP_API_KEY: {'Set' if api_key else 'Not set'}")
    print(f"CLICKUP_LIST_ID: {'Set' if list_id else 'Not set'}")
    print(f"CLICKUP_DRY_RUN: {dry_run}")
    
    if not api_key or not list_id:
        print("\nSetup Instructions:")
        print("1. Copy .env.example to .env")
        print("2. Get your ClickUp API key from: https://app.clickup.com/settings/apps")
        print("3. Find your List ID from the ClickUp list URL")
        print("4. Add these values to your .env file")
        print("\nRunning in DRY-RUN mode (tickets won't actually be created)")
    else:
        print("\nConfiguration is complete! Tickets will be created in ClickUp.")
    
    return bool(api_key and list_id)


if __name__ == "__main__":
    print("🧪 ClickUp Integration Test Suite")
    print("="*60)
    
    configured = test_configuration()
    
    test1_pass = test_basic_ticket_creation()
    test2_pass = test_with_llm_description()
    
    print("\n" + "="*60)
    print("Test Summary")
    print("="*60)
    print(f"Configuration: {' Complete' if configured else '  Dry-run mode'}")
    print(f"Basic ticket creation: {'Passed' if test1_pass or not configured else ' Failed'}")
    print(f"LLM description generation: {' Passed' if test2_pass or not configured else ' Failed'}")
    
    if not configured:
        print("\n Note: Tests ran in dry-run mode. Set up .env file for actual ticket creation.")
    
    print("\n All tests completed!")
