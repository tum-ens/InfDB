import argparse
import os
import subprocess  # nosec B404 - Docker registry authentication requires the Docker CLI.
from pathlib import Path

import yaml
from pyinfdb.config import InfdbConfig

base_dir = os.path.dirname(__file__)
input_path = os.path.join(base_dir, "config-sunpot.yml")
file_path = os.path.join(base_dir, ".env")


def generate_env(config, gml_dir, sunset_dir, output_path=file_path):
    password = config.get("CITYDBV4_PASSWORD")
    if not isinstance(password, str) or not password.strip():
        raise RuntimeError(
            "Set CITYDBV4_PASSWORD in config-sunpot.yml before generating .env. "
            "For an existing installation, copy the working password from the existing .env; "
            "it is not read automatically. See tools/sunpot/README.md for migration and rotation."
        )
    with open(output_path, "w") as f:
        # Write all UPPERCASE top-level keys
        for key, value in config.items():
            if key.isupper():
                f.write(f"{key}={value}\n")

        # Write loader dir
        f.write(f"GML_DIR={gml_dir}\n")

        # Write sunset dir
        f.write(f"SUNSET_DIR={sunset_dir}\n")


def docker_login(config):
    registry = "gitlab.lrz.de:5005"
    username = config.get("USERNAME")
    password = config.get("PASSWORD")

    if not username or not password:
        raise RuntimeError("Missing USERNAME or PASSWORD environment variable.")

    result = subprocess.run(  # nosec B603, B607 - Fixed Docker login argv; password via stdin, deployment PATH, no shell.
        ["docker", "login", registry, "-u", username, "--password-stdin"],
        check=False,
        input=password.encode(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    if result.returncode != 0:
        print(result.stderr.decode())
        raise RuntimeError(
            "Docker login failed.\n"
            "Please check USERNAME and PASSWORD in the supplied Sunpot configuration.\n"
            "Sunpot will not work unless Docker login is successful."
        )
    else:
        print("Docker login successful")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Generate the Sunpot environment from the current LoD2 configuration.")
    parser.add_argument("--config", default=input_path, help="Sunpot credentials YAML")
    parser.add_argument("--import-config", required=True, help="Active config-infdb-import.yml")
    parser.add_argument("--data-dir", required=True, help="Host directory mounted as ../data in infdb-import")
    parser.add_argument(
        "--sunset-dir", required=True, help="Existing relative SUNSET_DIR mount value for exported CSVs"
    )
    parser.add_argument("--output", default=file_path, help="Destination .env file")
    args = parser.parse_args()

    importer = InfdbConfig(tool_name="infdb-import", config_path=args.import_config)
    gml_dir = importer.get_value(["infdb-import", "sources", "lod2", "path", "gml"])
    if not isinstance(gml_dir, str) or not gml_dir.strip() or "{" in gml_dir:
        parser.error("Set infdb-import.sources.lod2.path.gml to a nonempty resolved path.")
    gml_dir = Path(gml_dir)
    if not gml_dir.is_absolute():
        gml_dir = Path(args.data_dir) / gml_dir
    # Compose prefixes GML_DIR with ../../ relative to tools/sunpot.
    gml_dir = os.path.relpath(gml_dir.resolve(), Path(__file__).resolve().parents[2])
    sunset_dir = args.sunset_dir
    if not sunset_dir.strip() or Path(sunset_dir).is_absolute():
        parser.error("Supply the existing nonempty relative SUNSET_DIR value.")

    with open(args.config, "r") as f:
        config = yaml.safe_load(f)

    docker_login(config)
    generate_env(config, gml_dir, sunset_dir, args.output)
