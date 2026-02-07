import os
import json
from openai import OpenAI
from pypdf import PdfReader, PdfWriter

def fill_form(history, form_template):
    client = OpenAI(
        base_url="https://openrouter.ai/api/v1",
        api_key=OPENROUTER_API_KEY,
    )

    system_prompt = f"""
    You are a data extraction assistant. Your goal is to map information from a source text (Markdown) to a destination form (PDF).

    ### INSTRUCTIONS:
    1. Analyze the history of the VLM reasoning and context.
    2. Extract relevant answers from the histroy.
    3. Output strictly valid JSON where keys match the form_template exactly.
    4. If data for a key is not found in the markdown, set the value to an empty string "".

    """

    user_message = f"""
    ### VLM CONTEXT (The data to extract):
    {history}

    ### Template form (The template to complete):
    {form_template}
    """

    try:
        completion = client.chat.completions.create(
            model=MODEL_NAME,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message}
            ],
        )

        response_text = completion.choices[0].message.content

        if "```json" in response_text:
            response_text = response_text.split("```json")[1].split("```")[0]
        elif "```" in response_text:
            response_text = response_text.split("```")[1].split("```")[0]

        return json.loads(response_text)
    except Exception as e:
        print(f"Error calling LLM or parsing JSON: {e}")
        print(f"Raw Response: {response_text if 'response_text' in locals() else 'None'}")
        return None
