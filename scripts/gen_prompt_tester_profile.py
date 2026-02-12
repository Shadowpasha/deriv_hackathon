import json
from openai import OpenAI


def generate_tester_system_prompt(user_profile):
    OPENROUTER_API_KEY = ""
    OPENROUTER_MODEL = "tngtech/deepseek-r1t2-chimera:free"

    instruction = (
        "You are a specialized QA Persona Generator. Your task is to analyze a raw 'User Profile Form' "
        "and generate a strict System Prompt for a Playwright UI Testing Agent.\n\n"

        "You must output the System Prompt strictly following this format:\n\n"

        "**Objective:** [Write a concise scenario based on the user's goal and expertise level]\n"
        "- **Language:** [Extract language. If non-English, specify: 'Prioritize UI in {Language}; translate errors if possible. if can't translate intuitively interact with UI depending on user technical expertise']\n"
        "- **Tech Constraints:** [Extract network speed and device type. Explicitly state viewport size (e.g., 'Mobile 375x812') and network throttling (e.g., 'Slow 3G, add 2s delay').]\n"
        "- **Behavioral Traits:** [Map the user's personality to testing behaviors. E.g., 'Impatience (fast clicks)', 'Confusion with technical jargon', or 'Methodical verification'.]\n\n"

        "### Rules:\n"
        "1. Do not output conversational text. Output ONLY the formatted System Prompt.\n"
        "2. Infer missing technical details based on the persona (e.g., if 'Elderly User', assume 'Larger Text/Zoom' and 'Slow Reaction Time').\n"
        "3. Ensure the 'Behavioral Traits' provide actionable instructions for the AI agent."
    )

    prompt_input = f"User Profile Form:\n{json.dumps(user_profile, indent=2)}\n\nGenerate the System Prompt:"

    client = OpenAI(
        base_url="https://openrouter.ai/api/v1",
        api_key=OPENROUTER_API_KEY,
    )

    try:
        completion = client.chat.completions.create(
            model=OPENROUTER_MODEL,
            messages=[
                {"role": "system", "content": instruction},  # Fixed variable name
                {"role": "user", "content": prompt_input}  # Fixed variable name
            ]
        )
        return completion.choices[0].message.content

    except Exception as e:
        return f"Error during API call: {str(e)}"

# sample profile
my_profile = {
    "expertise": "Complete Beginner",
    "language": "Spanish",
    "english_proficiency": "None",
    "technical_hardware": "Old Mobile Device",
    "Internet_Quality": "3G",
    "goal": "Try to Sign Up",
    "personality": "Impatient and easily confused by technical jargon"
}

system_prompt = generate_tester_system_prompt(my_profile)
print("--- GENERATED SYSTEM PROMPT ---")
print(system_prompt)