#!/usr/bin/env bash
# Run on a fresh Ubuntu EC2 (t3.micro) as the ubuntu user:
#   curl -O https://raw.githubusercontent.com/Sbt23s/weather/main/deploy/deploy.sh && bash deploy.sh
set -e
if ! swapon --show | grep -q swapfile; then
  sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile
  sudo mkswap /swapfile && sudo swapon /swapfile
  echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
fi
sudo apt update && sudo apt install -y python3-venv python3-pip nginx git
cd ~
[ -d weather ] || git clone https://github.com/Sbt23s/weather.git
cd weather && git pull
python3 -m venv venv && ./venv/bin/pip install -r requirements.txt
[ -f .env ] || { cp .env.example .env; echo ">>> Edit ~/weather/.env (DATABASE_URL, OPENWEATHER_API_KEY, SECRET_KEY), then re-run: sudo systemctl restart aqi"; }
sudo cp deploy/aqi.service /etc/systemd/system/aqi.service
sudo cp deploy/nginx-aqi.conf /etc/nginx/sites-available/aqi
sudo ln -sf /etc/nginx/sites-available/aqi /etc/nginx/sites-enabled/aqi
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t && sudo systemctl restart nginx
sudo systemctl daemon-reload && sudo systemctl enable --now aqi
echo "Done. Open http://<your-elastic-ip>"
