# Deploy on Oracle Cloud Always Free VM

For a small group of friends. One VM runs frontend, backend, and
Caddy (https). Friends open one URL and create their own account.
AI keys are BYOK; the operator key is not shared.

## 1. Create the VM (operator, in Oracle console)

1. Sign up for Oracle Cloud. A phone number and credit card are
   usually required for identity check. Do not upgrade to paid
   unless you decide to.
2. Create a Compute instance:
   - Shape: VM.Standard.A1.Flex, 2 OCPU, 12 GB memory (Always Free)
   - Image: Ubuntu
   - Add your SSH public key
3. In the VCN security list, allow ingress TCP 80 and 443.
   Keep SSH (22) limited to your own IP if possible.
4. Note the public IP address.

## 2. Get a free hostname

Use DuckDNS or a domain you own. Point the hostname at the VM
public IP. Example: `study-agent.duckdns.org`.

## 3. Install Docker on the VM

```bash
ssh ubuntu@<public-ip>
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER
# log out and back in
```

## 4. Put the app on the VM

```bash
git clone https://github.com/A-HiRo25/study-agent-ai.git
cd study-agent-ai
cp .env.example .env
```

Edit `.env`. Set only these values; never commit `.env`.

```text
APP_DOMAIN=study-agent.duckdns.org
APP_ENCRYPTION_KEY=<base64 for 32 bytes>
```

Generate the key:

```bash
python3 -c "import base64,os; print(base64.b64encode(os.urandom(32)).decode())"
```

Do not set `GEMINI_API_KEY`. Friends add their own key in Settings.

## 5. Start

```bash
docker compose -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.prod.yml ps
curl https://study-agent.duckdns.org/api/health
```

## 6. Check before inviting friends

1. Open the URL on a phone and create a test account.
2. Log out and log in again.
3. Import a small .ics file and check TODOs appear.
4. Add a personal Gemini key in Settings and run the test.
5. Restart the VM containers and confirm data remains:

```bash
docker compose -f docker-compose.prod.yml restart
```

6. Send friends the URL and the peer review request.

## Notes

- Always Free compute can be reclaimed if it stays idle for a long
  time. Keep backups of the `backend-data` volume.
- Back up before updates:

```bash
docker run --rm -v study-agent-ai_backend-data:/data -v "$PWD":/backup alpine \
  tar czf /backup/backend-data-backup.tgz -C /data .
```

- Update:

```bash
git pull
docker compose -f docker-compose.prod.yml up -d --build
```
