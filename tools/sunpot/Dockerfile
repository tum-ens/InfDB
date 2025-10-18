FROM python:3.12-slim

WORKDIR /app

COPY pyproject.toml /app/pyproject.toml

RUN pip install --upgrade pip
RUN pip install .

# Create the target directory in the image
RUN mkdir -p /app/tools/sunpot

# Copy your script into the image
COPY tools/sunpot/export_and_import.py /app/tools/sunpot/export_and_import.py

CMD ["python", "-u", "/app/tools/sunpot/export_and_import.py"]
