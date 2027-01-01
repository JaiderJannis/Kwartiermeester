ARG BUILD_FROM=alpine:3.20
FROM $BUILD_FROM

RUN apk add --no-cache python3 tzdata

WORKDIR /app
COPY capaciteit.py zoeker.py analyse.py planner.py bronnen.py delen.py tarieven.py waakhond.py nacht.py lamp.py zonalarm.py insteken.py factuur.py jaarkost.py piek.py toestellen.py /app/
COPY web /app/web

CMD ["python3", "-u", "/app/capaciteit.py"]
