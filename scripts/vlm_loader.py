import torch
from transformers import AutoTokenizer, AutoModel
from PIL import Image
from io import BytesIO
from scripts.utils import load_image_internvl

device = "cuda:0" if torch.cuda.is_available() else "cpu"
torch_dtype = torch.bfloat16 if torch.cuda.is_available() else torch.float32

vision_tokenizer = None
vision_model = None

def load_vlm():
    global vision_tokenizer, vision_model
    if vision_model is not None:
        return vision_tokenizer, vision_model
        
    print("Initializing Local Vision Model (InternVL2-1B)...")
    try:
        vision_tokenizer = AutoTokenizer.from_pretrained("OpenGVLab/InternVL2-1B", trust_remote_code=True, use_fast=False)
        vision_model = AutoModel.from_pretrained(
            "OpenGVLab/InternVL2-1B",
            torch_dtype=torch_dtype,
            low_cpu_mem_usage=True,
            use_flash_attn=False,
            trust_remote_code=True
        ).eval().to(device)
        print(f"Local Vision Ready on {device}")
    except Exception as e:
        print(f"Error loading Local Vision: {e}")
        vision_model = None
        vision_tokenizer = None
    return vision_tokenizer, vision_model

def local_vision_request(prompt, image_bytes):
    tokenizer, model = load_vlm()
    if not model or not tokenizer:
        return "LOCAL VISION ERROR: Model not loaded."
    
    image = Image.open(BytesIO(image_bytes)).convert("RGB")
    pixel_values = load_image_internvl(image).to(torch_dtype).to(device)
    
    question = (
        f"<image>\n"
        f"Act as a highly critical UI/UX Quality Assurance auditor. Analyze this mobile screen with a 'zero-tolerance' for visual flaws.\n"
        f"Focus specifically on: {prompt}\n\n"
        f"CRITICAL CHECKS:\n"
        f"1. **Floating Elements**: Look for text or icons that seem 'lost' or floating outside of their containers/buttons.\n"
        f"2. **Alignment & Spacing**: Identify any components that are slightly misaligned, overlapping, or have inconsistent padding.\n"
        f"3. **Artifacts**: Point out any 'weird' looking buttons, broken textures, or text that appears where it shouldn't.\n"
        f"4. **Visual Hierarchy**: Note if any important information is being overshadowed by less important elements.\n\n"
        f"Be brutally honest and specific about any visual inconsistencies you find."
    )
    generation_config = dict(max_new_tokens=512, do_sample=False)
    
    try:
        response = vision_model.chat(vision_tokenizer, pixel_values, question, generation_config)
        return f"Crirical Visual Analysis: {response}"
    except Exception as e:
        return f"LOCAL VISION ERROR: {str(e)}"
