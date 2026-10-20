FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# VISION=on doinstalowuje torch z CUDA i paczki do wykrywania obiektu (kilka GB).
ARG VISION=off
COPY requirements-vision.txt .
RUN if [ "$VISION" = "on" ]; then \
        pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cu124 torch==2.5.1 && \
        pip install --no-cache-dir -r requirements-vision.txt; \
    fi

COPY . .

EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
