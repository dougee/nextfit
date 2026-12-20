FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PLAYWRIGHT_BROWSERS_PATH=/ms-playwright NEXTFIT_HOST=0.0.0.0 NEXTFIT_DB=/data/nextfit.db
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && python -m playwright install --with-deps chromium && useradd --create-home --uid 10001 nextfit && mkdir /data && chown nextfit:nextfit /data
COPY nextfit ./nextfit
USER nextfit
EXPOSE 8765
CMD ["python","-m","nextfit.app"]
