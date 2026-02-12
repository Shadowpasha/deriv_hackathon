import torch
import os
# Reduce fragmentation
os.environ["PYTORCH_CUDA_ALLOC_CONF"] = "expandable_segments:True"

from transformers import AutoProcessor, AutoModelForImageTextToText, BitsAndBytesConfig
from ui_tars.action_parser import parse_action_to_structure_output, parsing_response_to_pyautogui_code
import pyautogui
from PIL import Image
import time
import re
import gc

device = "cuda" if torch.cuda.is_available() else "cpu"
torch_dtype = torch.bfloat16 if torch.cuda.is_available() else torch.float32

# 4-bit quantization config
quantization_config = BitsAndBytesConfig(
    load_in_4bit=True,
    bnb_4bit_compute_dtype=torch.float16,
    bnb_4bit_quant_type="nf4",
)

processor = AutoProcessor.from_pretrained(
    "ByteDance-Seed/UI-TARS-2B-SFT", 
    use_fast=False, 
    size={"shortest_edge": 224, "longest_edge": 224}
)
model = AutoModelForImageTextToText.from_pretrained(
    "ByteDance-Seed/UI-TARS-2B-SFT",
    torch_dtype=torch_dtype,
    quantization_config=quantization_config,
    device_map="auto",
)

pyautogui.FAILSAFE = False

# Capture screenshot and get screen size
scr_width, scr_height = pyautogui.size()

# Maintain message history for multi-turn agent
messages = []
task_instruction = "you are a browser agent. you need to go to firefox and go to google.com"

print(f"Starting agent with instruction: {task_instruction}")

step_count = 0
max_steps = 15

while step_count < max_steps:
    step_count += 1
    print("\n" + "="*50)
    print(f"Observation Step {step_count}/{max_steps}")
    image = pyautogui.screenshot()
    
    if step_count == 1:
        prompt_text = f"""
            You are a GUI agent. You are given a task and your action history, with screenshots. You need to perform the next action to complete the task.

            ## Output Format
            ```
            Thought: ...
            Action: ...
            ```
            ## Action Space

            click(point='<point>x1 y1</point>')
            left_double(point='<point>x1 y1</point>')
            right_single(point='<point>x1 y1</point>')
            drag(start_point='<point>x1 y1</point>', end_point='<point>x2 y2</point>')
            hotkey(key='ctrl c') # Split keys with a space and use lowercase. Also, do not use more than 3 keys in one hotkey action.
            type(content='xxx') # Use escape characters \\', \\", and \\n in content part to ensure we can parse the content in normal python string format. If you want to submit your input, use \\n at the end of content. 
            scroll(point='<point>x1 y1</point>', direction='down or up or right or left') # Show more information on the `direction` side.
            wait() #Sleep for 5s and take a screenshot to check for any changes.
            finished(content='xxx') # Use escape characters \\', \\", and \\n in content part to ensure we can parse the content in normal python string format.


            ## Note
            - Use English in `Thought` part.
            - Write a small plan and finally summarize your next action (with its target element) in one sentence in `Thought` part.

            ## User Instruction
            {task_instruction}"""
    else:
        prompt_text = "Continue"

    # Append user message with image only for the current step
    new_user_message = {
        "role": "user",
        "content": [
            {"type": "image", "image": image},
            {"type": "text", "text": prompt_text}
        ]
    }
    messages.append(new_user_message)

    inputs = processor.apply_chat_template(
        messages,
        add_generation_prompt=True,
        tokenize=True,
        return_dict=True,
        return_tensors="pt",
    ).to(model.device)

    print("Generating action...")
    outputs = model.generate(**inputs, max_new_tokens=300)
    response = processor.decode(outputs[0][inputs["input_ids"].shape[-1]:], skip_special_tokens=True)
    print(f"Raw response: {response}")

    # Append assistant response to history
    messages.append({
        "role": "assistant",
        "content": [{"type": "text", "text": response}]
    })

    # Clean trailing junk and unexpected tokens
    cleaned_response = response.split("<|im_end|>")[0].strip()
    if cleaned_response.endswith("))"):
        cleaned_response = cleaned_response[:-1]
    
    # Quick fix for model outputting `start='(x,y)'` instead of `point='<point>x y</point>'`
    def replacer(match):
        x, y = match.group(1), match.group(2)
        return f"point='<point>{x} {y}</point>'"
    
    # Replace start='(x,y)' or point='(x,y)' with point='<point>x y</point>'
    cleaned_response = re.sub(r"(?:start|point)='\(\s*(\d+),\s*(\d+)\s*\)'", replacer, cleaned_response)

    print(f"Cleaned response: {cleaned_response}")

    try:
        parsed_dict = parse_action_to_structure_output(
            cleaned_response,
            factor=1000, # Use 1000 for UI-TARS normalized coordinates
            origin_resized_height=scr_height,
            origin_resized_width=scr_width,
            model_type="" # Default to factor division
        )
        print(f"Parsed dict: {parsed_dict}")
        
        # Check termination
        if any(d.get('action_type') == 'finished' for d in parsed_dict):
            print("Task finished by agent.")
            break
            
        parsed_pyautogui_code = parsing_response_to_pyautogui_code(
            responses=parsed_dict,
            image_height=scr_height,
            image_width=scr_width,
            scale_factor=1 # Output code with absolute pixels
        )
        
        # Replace pyperclip with pyautogui.write to avoid Qt/xcb crashes
        # Pattern match the specific code block generated by ui_tars
        parsed_pyautogui_code = re.sub(
            r"import pyperclip\s+pyperclip\.copy\('(.*?)'\)\s+pyautogui\.hotkey\('ctrl', 'v'\)\s+time\.sleep\(0\.5\)",
            r"pyautogui.write('\1')",
            parsed_pyautogui_code,
            flags=re.DOTALL
        )
        
        print(f"Executing PyAutoGUI code:\n{parsed_pyautogui_code}")
        
        # Safe-ish execution of the generated code
        exec(parsed_pyautogui_code)
        
    except Exception as e:
        print(f"Error in parsing or execution: {e}")
    
    print("Waiting for GUI update...")
    
    # Explicit memory cleanup
    gc.collect()
    torch.cuda.empty_cache()
    
    time.sleep(3)