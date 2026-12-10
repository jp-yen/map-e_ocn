FROM python:3.15-alpine

RUN apk update && apk upgrade && \
    apk add --no-cache iproute2 bind-tools nftables

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1

COPY mape_provisioning_server.py mape_calc.py mape_config.py mape_net.py mape_env.py /app/

RUN chmod +x /app/mape_provisioning_server.py

EXPOSE 443

ENTRYPOINT ["/usr/local/bin/python3", "/app/mape_provisioning_server.py"]
