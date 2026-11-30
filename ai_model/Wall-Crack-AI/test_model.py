print("TEST STARTED")

from ultralytics import YOLO

print("Loading model...")

model = YOLO("models/best.pt")

print("Wall Crack AI loaded successfully!")
print("Model classes:", model.names)