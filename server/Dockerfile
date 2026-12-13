FROM python:3.10-slim
WORKDIR /app
RUN apt-get update && apt-get install -y libgl1 libglib2.0-0 libgomp1 && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir paddlepaddle==3.0.0 paddleocr==3.0.0 fastapi uvicorn requests pillow pillow-heif
ENV FLAGS_use_mkldnn=0 OMP_NUM_THREADS=4
COPY app.py recognition.py ./
CMD ["uvicorn","app:app","--host","0.0.0.0","--port","8080"]
