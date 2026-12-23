FROM alpine:latest

# syslog-ng (SCL含む) と logrotate のインストール
RUN apk update && apk upgrade && \
    apk add --no-cache syslog-ng syslog-ng-scl logrotate tzdata

# 設定ファイルとエントリポイントスクリプトを配置
COPY logrotate.conf /etc/logrotate.d/syslog-ng
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh && chmod 0644 /etc/logrotate.d/syslog-ng

ENTRYPOINT ["/entrypoint.sh"]
