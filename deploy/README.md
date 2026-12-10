# Deploy on a VPS (Ubuntu)

```bash
# once
curl -fsSL https://get.docker.com | sh
git clone https://github.com/chikara9099/Ruet-Hackathon-Preli.git && cd Ruet-Hackathon-Preli
cp .env.example .env && nano .env              # put the OpenAI key
# ports 80 and 443 must be open in the cloud firewall / security group

# every deploy
git pull
NW_HOST=<ip-with-dashes>.sslip.io docker compose -f deploy/docker-compose.yml up -d --build
curl https://<ip-with-dashes>.sslip.io/health   # {"status":"ok"}
docker compose -f deploy/docker-compose.yml logs -f app
```

- `sslip.io`: `203-0-113-7.sslip.io` resolves to 203.0.113.7, and Caddy gets a Let's Encrypt cert for it automatically.
- Single container, single worker. Don't scale it: state is in memory.
- The compiled-rule cache persists in the `nwdata` volume across restarts.
- **Don't redeploy after 10 PM.** A restart during evaluation drops the nights that are in flight.

## Latency tuning (nginx + uvicorn on the VPS)
Server compute is about 0.2-0.3 ms per request, so latency is mostly network, TLS and the proxy. Recommended setup:

**uvicorn** (one worker, always):
```bash
uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1 \
  --loop uvloop --http httptools --no-access-log --log-level warning \
  --timeout-keep-alive 75 --backlog 2048
```

**nginx** (reuse upstream connections; resume TLS sessions; allow long waits for held-back events):
```nginx
upstream nightwatch { server 127.0.0.1:8000; keepalive 64; }
server {
    listen 443 ssl http2;
    # ssl_certificate ... (unchanged)
    ssl_session_cache   shared:SSL:10m;
    ssl_session_timeout 1h;
    keepalive_timeout   75s;
    keepalive_requests  10000;
    location / {
        proxy_pass http://nightwatch;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host $host;
        proxy_read_timeout 15s;
        proxy_buffering off;
    }
}
```
Then run `sudo nginx -t && sudo systemctl reload nginx`. Never put more than one app worker behind nginx: nights live in memory.

**OpenAI:** with `OPENAI_API_KEY` set, the app pings OpenAI every `NW_LLM_WARM_S` (240 s) to keep the TLS connection and the prompt cache warm. The cost is about $0.5 over 48 h on gpt-6-luna. This is what keeps a cold ruleset compile near 1 round trip.
