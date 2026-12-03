git clone https://github.com/3liz/lizmap-docker-compose.git
cd lizmap-docker-compose
./configure.sh configure

docker compose pull
LIZMAP_PORT=0.0.0.0:8090 docker compose up

# Example copy command for validation projects:
# scp -J user@bastion.example.invalid:22 infdb_validation\ 3.* user@lizmap.example.invalid:lizmap-docker-compose/lizmap/instances/infdb
