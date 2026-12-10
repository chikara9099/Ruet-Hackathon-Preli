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
