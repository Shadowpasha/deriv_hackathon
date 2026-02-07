from transformers import AutoProcessor, AutoModelForImageTextToText

print("Loading Florence-2 Processor...")
try:
    processor = AutoProcessor.from_pretrained("microsoft/Florence-2-base", trust_remote_code=True)
    print("Success loading processor!")
except Exception as e:
    print(f"Error loading processor: {e}")

print("Loading Florence-2 Model...")
try:
    model = AutoModelForImageTextToText.from_pretrained("microsoft/Florence-2-base", trust_remote_code=True)
    print("Success loading model!")
except Exception as e:
    print(f"Error loading model: {e}")
