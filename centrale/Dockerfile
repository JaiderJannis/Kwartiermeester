# Bouwen vanuit de hoofdmap van de repository:  docker build -f centrale/Dockerfile -t kwartiermeester-centrale .
FROM python:3.12-alpine
RUN adduser -D -u 1000 km && mkdir /data && chown km /data
WORKDIR /app
COPY centrale/centrale.py /app/centrale.py
COPY capaciteit/web/index.html /app/web/index.html
ENV KMC_DATA=/data KMC_WEB=/app/web KMC_POORT=8099
USER km
VOLUME /data
EXPOSE 8099
HEALTHCHECK CMD wget -qO- http://127.0.0.1:8099/gezond || exit 1
CMD ["python3", "/app/centrale.py"]
