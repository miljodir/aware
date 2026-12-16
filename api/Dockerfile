FROM python:3.15-alpine
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
WORKDIR /src

COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

COPY . /src
RUN python -m compileall -q /src && chmod -R a+rX /src

USER 1000:3000
EXPOSE 5000
CMD ["python", "-m", "waitress", "--host=0.0.0.0", "--port=5000", "--threads=8", "--outbuf-overflow=16777216", "app:app"]
