# Dokploy sandbox image that Orca can reach over SSH without an open port.
# Dokploy runs it as uid 1000 with every capability dropped, so sshd is started per
# connection (`docker exec -i <container> sshd -i`) and needs no root and no daemon.
FROM node:26-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends openssh-server git ca-certificates curl procps python3 make g++ \
 && rm -rf /var/lib/apt/lists/* /etc/ssh/ssh_host_* \
 && usermod -p '*' node \
 && npm install -g @anthropic-ai/claude-code pnpm@11.1.2 && npm cache clean --force
# usermod: a locked account ("!") is refused by sshd even with a key; "*" only disables passwords.
COPY sshd_config /etc/ssh/sshd_config_orca
USER node
WORKDIR /home/node
