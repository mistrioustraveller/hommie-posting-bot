# Hommie Posting Bot — Hugging Face Space (Docker SDK)
# Free CPU Basic Space. The Space serves a status page on port 7860 and
# runs bot.py on a best-effort schedule. See README.md for setup and
# honest limitations (free Spaces sleep; GitHub Actions is the reliable
# scheduler). Credentials come from Space Secrets, never from this image.
FROM python:3.12-slim

# Hugging Face Spaces run as user 1000; create it and own the app dir.
RUN useradd -m -u 1000 user
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=user:user . .
USER user

EXPOSE 7860
CMD ["python", "app.py"]
