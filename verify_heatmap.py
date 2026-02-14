
import cv2
import numpy as np
import os
from datetime import datetime

def test_heatmap_drawing():
    # 1. Create a larger dummy image (e.g., iPhone 12 at 3x scale: 1170x2532)
    img_path = "test_screenshot_scaled.png"
    v_width, v_height = 390, 844
    scale = 3
    img = np.zeros((v_height * scale, v_width * scale, 3), dtype=np.uint8)
    img[:] = (255, 255, 255) # White background
    cv2.imwrite(img_path, img)
    
    # 2. Mock clicks (in CSS pixels)
    clicks = [(100, 150), (200, 300)]
    
    # 3. Simulate implementation logic with scaling
    print(f"Processing {img_path} with clicks {clicks} and scale {scale}...")
    try:
        img = cv2.imread(img_path)
        if img is not None:
            h_img, w_img = img.shape[:2]
            v_info = {"width": v_width, "height": v_height}
            scale_x = w_img / v_info['width']
            scale_y = h_img / v_info['height']
            
            overlay = img.copy()
            for (cx, cy) in clicks:
                sx, sy = int(cx * scale_x), int(cy * scale_y)
                r_outer = int(20 * scale_x)
                r_inner1 = int(10 * scale_x)
                r_inner2 = int(5 * scale_x)
                
                print(f"Drawing click at ({cx}, {cy}) -> Scaled: ({sx}, {sy}), Radius: {r_outer}")
                
                # Draw a glowing/pulsing effect (outer circle)
                cv2.circle(overlay, (sx, sy), r_outer, (0, 0, 255), -1)
                # Inner solid circle
                cv2.circle(img, (sx, sy), r_inner1, (255, 255, 255), max(1, int(2 * scale_x)))
                cv2.circle(img, (sx, sy), r_inner2, (0, 0, 255), -1)
            
            # Blend the overlay for a heatmap-like transparency
            alpha = 0.4
            img = cv2.addWeighted(overlay, alpha, img, 1 - alpha, 0)
            cv2.imwrite("test_screenshot_scaled_output.png", img)
            print("Successfully saved test_screenshot_scaled_output.png")
    except Exception as e:
        print(f"Error: {e}")

if __name__ == "__main__":
    test_heatmap_drawing()
