FROM python:3.12-alpine

RUN apk add --no-cache curl bash && pip install --no-cache-dir pyyaml==6.0.2
WORKDIR /app
COPY autosort.py .

ENV PYTHONUNBUFFERED=1
VOLUME /config
ENTRYPOINT ["python", "/app/autosort.py"]
