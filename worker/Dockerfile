FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py retry_utils.py geom_utils.py ./
COPY test.kml /app/test.kml

CMD ["python", "main.py"]
