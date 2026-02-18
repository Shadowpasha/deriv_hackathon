import requests
import random
import time
from smolagents import Model
from smolagents.models import ChatMessage, MessageRole

class OpenRouterModel(Model):
    def __init__(self, api_key: str, model_id: str):
        self.api_key = api_key
        self.model_id = model_id
        self.url = "https://openrouter.ai/api/v1/chat/completions"
    
    def generate(self, messages, stop_sequences=None, grammar=None, **kwargs):
        formatted_messages = []
        for msg in messages:
            if isinstance(msg, ChatMessage):
                role = "user" if msg.role == MessageRole.USER else "assistant" if msg.role == MessageRole.ASSISTANT else "system"
                formatted_messages.append({"role": role, "content": msg.content})
            elif isinstance(msg, dict):
                formatted_messages.append(msg)
        
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        data = {
            "model": self.model_id, 
            "messages": formatted_messages, 
            "max_tokens": kwargs.get("max_new_tokens", 2829),
            "reasoning": {"enabled": True}
        }
        
        for attempt in range(10):
            try:
                response = requests.post(self.url, headers=headers, json=data, timeout=120)
                response.raise_for_status()
                result = response.json()
                content = result['choices'][0]['message']['content']
                return ChatMessage(role=MessageRole.ASSISTANT, content=content)
            except Exception as e:
                error_msg = str(e)
                try:
                    if 'response' in locals() and response is not None:
                        error_msg = f"{e} - Raw Response: {response.text}"
                except: pass
                
                wait_time = (2 ** attempt) + random.uniform(0, 1)
                print(f"OpenRouter Error: {error_msg}")
                print(f"Retrying in {wait_time:.1f}s... (Attempt {attempt+1}/10)")
                time.sleep(wait_time)
        raise Exception("Failed to get response from OpenRouter.")
