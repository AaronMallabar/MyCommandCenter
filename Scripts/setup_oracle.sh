#!/bin/bash
# Ensure standard paths are available
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:$PATH"
# Setup script for MyCommandCenter on Oracle Linux (Ubuntu)

echo "🚀 Starting MyCommandCenter Setup..."

# 1. Update system
sudo apt update && sudo apt upgrade -y

# 2. Install dependencies
sudo apt install -y python3-pip python3-venv git nginx

# 3. Create virtual environment
python3 -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
pip install gunicorn

# 4. Setup Service & Sudoers Permission for Self-Update
echo "⚙️ Configuring Systemd Service..."
sudo cp commandcenter.service /etc/systemd/system/commandcenter.service
sudo systemctl daemon-reload
sudo systemctl enable commandcenter.service

echo "ubuntu ALL=(ALL) NOPASSWD: /bin/systemctl restart commandcenter.service, /usr/bin/systemctl restart commandcenter.service" | sudo tee /etc/sudoers.d/commandcenter_update
sudo chmod 0440 /etc/sudoers.d/commandcenter_update

# 5. Setup Nginx
echo "🌐 Configuring Nginx..."
sudo cp nginx.conf /etc/nginx/sites-available/mycommandcenter
sudo ln -s /etc/nginx/sites-available/mycommandcenter /etc/nginx/sites-enabled/
sudo rm /etc/nginx/sites-enabled/default
sudo nginx -t && sudo systemctl restart nginx

echo "✅ Setup complete! Use 'sudo systemctl start commandcenter.service' to launch."
echo "💡 Remember to create your .env file with your GARMIN and AI keys."
