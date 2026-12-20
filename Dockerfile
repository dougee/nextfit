FROM python:3.12-slim
WORKDIR /app
ARG NEXTFIT_BOOKING_BROWSER=firefox
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PLAYWRIGHT_BROWSERS_PATH=/ms-playwright NEXTFIT_HOST=0.0.0.0 NEXTFIT_DB=/data/nextfit.db
ENV NEXTFIT_BOOKING_BROWSER=$NEXTFIT_BOOKING_BROWSER
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && case "$NEXTFIT_BOOKING_BROWSER" in \
         chromium) python -m playwright install --with-deps chromium ;; \
         firefox) python -m playwright install --with-deps chromium firefox ;; \
         *) exit 1 ;; \
       esac \
    && useradd --create-home --uid 10001 nextfit \
    && mkdir /data \
    && chown nextfit:nextfit /data
COPY nextfit ./nextfit
USER nextfit
EXPOSE 8765
CMD ["python","-m","nextfit.app"]
