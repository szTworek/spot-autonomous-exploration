# Używamy lekkiego obrazu Pythona
FROM python:3.11-slim

# Katalog roboczy w kontenerze
WORKDIR /app

# Kopiujemy plik z zależnościami i instalujemy je
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Kopiujemy całą resztę kodu
COPY . .

# Wystawiamy port
EXPOSE 8000

# Uruchamiamy serwer uvicorn
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]