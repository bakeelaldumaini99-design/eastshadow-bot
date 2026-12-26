FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py ./
# اربط قرصًا دائمًا بالمسار /data إذا لم تستخدم PostgreSQL
ENV DB_PATH=/data/eastshadow.db BACKUP_DIR=/data/backups PYTHONUNBUFFERED=1
RUN mkdir -p /data
CMD ["python", "bot.py"]
