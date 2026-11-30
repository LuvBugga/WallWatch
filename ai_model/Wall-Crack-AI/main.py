import uuid
from fastapi import FastAPI, UploadFile, File, HTTPException
from ultralytics import YOLO
from PIL import Image
from pathlib import Path
import io
import time

app = FastAPI(title="Wall Crack Detection API")

# Load the trained model once
model = YOLO("models/best.pt")


@app.get("/")
def home():
    return {"message": "Wall Crack AI API is running!"}


@app.get("/health")
def health():
    return {
        "status": "healthy",
        "model": "loaded",
        "classes": model.names
    }



@app.post("/predict")
async def predict(file: UploadFile = File(...)):

    if file.content_type not in ["image/jpeg", "image/png", "image/webp"]:
        raise HTTPException(
            status_code=400,
            detail="Please upload a JPG, PNG or WEBP image."
        )

    image_bytes = await file.read()

    if len(image_bytes) > 8 * 1024 * 1024:
        raise HTTPException(
            status_code=413,
            detail="Image too large. Maximum 8 MB."
        )

    try:
        image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    except Exception:
        raise HTTPException(
            status_code=400,
            detail="Invalid image file."
        )

    start_time = time.time()

    results = model.predict(
        source=image,
        conf=0.25,
        verbose=False
    )

    result = results[0]

    # Save annotated prediction image
    project_dir = Path(__file__).resolve().parent
    output_dir = project_dir / "results"
    output_dir.mkdir(parents=True, exist_ok=True)

    output_path = output_dir / f"prediction_{uuid.uuid4().hex[:8]}.jpg"

    result.save(filename=str(output_path))

    print("IMAGE SAVED:", output_path.resolve())
    print("FILE EXISTS:", output_path.exists())

    detections = []

    if result.boxes is not None:
        for i, box in enumerate(result.boxes):
            x1, y1, x2, y2 = box.xyxy[0].tolist()

            detections.append({
                "class": model.names[int(box.cls[0])],
                "confidence": round(float(box.conf[0]), 3),
                "box": {
                    "x1": round(x1, 2),
                    "y1": round(y1, 2),
                    "x2": round(x2, 2),
                    "y2": round(y2, 2)
                }
            })

    elapsed = round(time.time() - start_time, 3)

    return {
        "crack_detected": len(detections) > 0,
        "crack_count": len(detections),
        "detections": detections,
        "predicted_image": output_path.name,
        "image_url": f"/results/{output_path.name}",
        "inference_time_seconds": elapsed
    }

from fastapi.responses import FileResponse

@app.get("/results/{filename}")
async def get_prediction_image(filename: str):
    results_dir = Path(__file__).resolve().parent / "results"
    image_path = (results_dir / filename).resolve()

    if image_path.parent != results_dir.resolve() or not image_path.is_file():
        raise HTTPException(status_code=404, detail="Image not found")

    return FileResponse(
        image_path,
        media_type="image/jpeg",
        filename=filename
    )



