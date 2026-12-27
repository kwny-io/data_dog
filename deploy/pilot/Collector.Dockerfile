# Compose supplies the exact API build through additional_contexts.
FROM pilot_api
USER root
RUN pip install --no-cache-dir paho-mqtt==2.1.0 \
    && mkdir -p /var/lib/data-dog/spool \
    && chown appuser /var/lib/data-dog/spool
COPY collector.py /opt/pilot/collector.py
USER appuser
HEALTHCHECK NONE
CMD ["python", "/opt/pilot/collector.py"]
