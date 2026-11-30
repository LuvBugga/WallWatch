
from ultralytics import YOLO

model = YOLO("models/best.pt")

image_path = "test_image/wall.jpg"

results = model.predict(
    source=image_path,
    conf=0.25,
    save=True
)

for result in results:
    print("Cracks detected:", len(result.boxes))
    print("Results saved successfully!")
