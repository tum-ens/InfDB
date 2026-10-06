bash ./infdb.sh stop
docker volume rm infdb-import-data infdb-demo-db-data
docker volume create infdb-import-data
bash ./infdb.sh start
