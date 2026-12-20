# Exposure stage-2 service: Python standard library only, no runtime network needed.
FROM python:3.12-alpine
WORKDIR /app
COPY app.py service.py state.py store.py validation.py versions.py dashboard.py ./
ENV PORT=8080
ENV PYTHONUNBUFFERED=1
EXPOSE 8080
CMD ["python", "-u", "app.py"]
