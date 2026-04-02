"""
Download functions for MaStR export data and XSD schema files.
"""

import logging
import os
import time
import zipfile
from io import BytesIO

import requests

_CHUNK_SIZE: int = 65536
_TIMEOUT_PAGE: int = 30
_TIMEOUT_FILE: int = 300
_LOG_INTERVAL_BYTES: int = 10 * 1024 * 1024  # log every 10 MB


def download_docs_zip(xsd_dir: str, docs_zip_url: str, log: logging.Logger) -> str | None:
    """
    Downloads the MaStR documentation ZIP file (contains XSD schema files).

    Args:
        xsd_dir: Target directory for the temporary ZIP file
        docs_zip_url: URL of the documentation ZIP
        log: Logger instance

    Returns:
        Path to the downloaded ZIP file, or None on error
    """
    os.makedirs(xsd_dir, exist_ok=True)
    docs_zip_path = os.path.join(xsd_dir, '_docs_temp.zip')

    try:
        response = requests.get(docs_zip_url, stream=True, timeout=_TIMEOUT_FILE)
        response.raise_for_status()
        log.info('MaStR: Starting download: XSD documentation ZIP...')

        downloaded = 0
        next_log = _LOG_INTERVAL_BYTES
        with open(docs_zip_path, 'wb') as f:
            for chunk in response.iter_content(chunk_size=_CHUNK_SIZE):
                if chunk:
                    f.write(chunk)
                    downloaded += len(chunk)
                    if downloaded >= next_log:
                        print(f'Docs ZIP: {downloaded / (1024 ** 2):.0f} MB downloaded', flush=True)
                        next_log += _LOG_INTERVAL_BYTES

        return docs_zip_path

    except Exception as e:
        log.error(f'MaStR: ERROR during XSD download: {e}')
        if os.path.exists(docs_zip_path):
            os.remove(docs_zip_path)
        return None


def extract_xsds_from_docs_zip(docs_zip_path: str, xsd_dir: str) -> int:
    """
    Extracts all XSD files from the documentation ZIP.

    Searches for .xsd files both directly in the ZIP and in nested ZIPs.

    Args:
        docs_zip_path: Path to the documentation ZIP
        xsd_dir: Target directory for the extracted XSD files

    Returns:
        Number of extracted XSD files
    """
    xsd_count = 0

    with zipfile.ZipFile(docs_zip_path, 'r') as docs_zip:
        all_entries = docs_zip.namelist()

        for entry in all_entries:
            if entry.endswith('.xsd'):
                filename = os.path.basename(entry)
                with docs_zip.open(entry) as src:
                    with open(os.path.join(xsd_dir, filename), 'wb') as dst:
                        dst.write(src.read())
                xsd_count += 1

        for entry in all_entries:
            if entry.endswith('.zip'):
                with docs_zip.open(entry) as inner_zip_data:
                    with zipfile.ZipFile(BytesIO(inner_zip_data.read())) as inner_zip:
                        for inner_entry in inner_zip.namelist():
                            if inner_entry.endswith('.xsd'):
                                filename = os.path.basename(inner_entry)
                                with inner_zip.open(inner_entry) as src:
                                    with open(os.path.join(xsd_dir, filename), 'wb') as dst:
                                        dst.write(src.read())
                                xsd_count += 1

    return xsd_count


def ensure_xsd_files(xsd_dir: str, docs_zip_url: str, log: logging.Logger) -> bool:
    """
    Downloads the MaStR documentation ZIP and extracts XSD files into xsd_dir.

    Always downloads fresh — the caller is responsible for clearing xsd_dir
    beforehand if needed.

    Args:
        xsd_dir: Directory for XSD files
        docs_zip_url: URL of the documentation ZIP
        log: Logger instance

    Returns:
        True if XSD files were extracted successfully, False on error
    """
    log.info('MaStR: Downloading XSD documentation ZIP...')

    docs_zip_path = download_docs_zip(xsd_dir, docs_zip_url, log)
    if not docs_zip_path:
        return False

    try:
        xsd_count = extract_xsds_from_docs_zip(docs_zip_path, xsd_dir)

        if xsd_count == 0:
            log.error('MaStR: No XSD files found in documentation ZIP')
            return False

        log.info(f'MaStR: {xsd_count} XSD files extracted to {xsd_dir}')
        return True

    except Exception as e:
        log.error(f'MaStR: ERROR during extraction: {e}')
        return False

    finally:
        if docs_zip_path and os.path.exists(docs_zip_path):
            os.remove(docs_zip_path)


def download_mastr_zip(output_dir: str, download_page_url: str,
                       download_url_prefix: str, log: logging.Logger) -> str | None:
    """
    Downloads the MaStR bulk data export (ZIP file).

    Reads the current download URL from the MaStR download page by searching
    for download_url_prefix. The ZIP filename includes the export date. 
    If a file with exactly that name already exists locally, the download is 
    skipped — the existing file is used as-is.

    Args:
        output_dir: Target directory for the ZIP file
        download_page_url: URL of the MaStR download page
        download_url_prefix: URL prefix to search for on the download page
        log: Logger instance

    Returns:
        Path to the ZIP file, or None on error
    """
    os.makedirs(output_dir, exist_ok=True)

    try:
        response = requests.get(download_page_url, timeout=_TIMEOUT_PAGE)
        response.raise_for_status()
    except Exception as e:
        log.error(f'ERROR: Failed to fetch download page: {e}')
        return None

    url_start = response.text.find(download_url_prefix)
    if url_start == -1:
        log.error('ERROR: Download URL not found in page!')
        return None

    zip_pos = response.text.find('.zip', url_start, url_start + 200)
    if zip_pos == -1:
        log.error('ERROR: .zip extension not found near download URL!')
        return None

    download_url = response.text[url_start:zip_pos + 4]
    filename = download_url.split('/')[-1]
    zip_path = os.path.join(output_dir, filename)

    # If this exact ZIP is already present, skip the download
    if os.path.exists(zip_path):
        file_size_gb = os.path.getsize(zip_path) / (1024 ** 3)
        log.info(f'ZIP already exists: {filename} ({file_size_gb:.2f} GB) – using existing file')
        return zip_path

    try:
        head = requests.head(download_url, timeout=_TIMEOUT_PAGE)
        total_size = int(head.headers.get('content-length', 0))
        total_str = f'{total_size / (1024 ** 2):.0f} MB' if total_size else '? MB'
        log.info(f'Starting download: {filename} ({total_str})...')

        response = requests.get(download_url, stream=True, timeout=_TIMEOUT_FILE)
        response.raise_for_status()

        t_start = time.time()
        downloaded = 0
        next_log = _LOG_INTERVAL_BYTES
        with open(zip_path, 'wb') as output_file:
            for chunk in response.iter_content(chunk_size=_CHUNK_SIZE):
                if chunk:
                    output_file.write(chunk)
                    downloaded += len(chunk)
                    if downloaded >= next_log:
                        print(f'MaStR ZIP: {downloaded / (1024 ** 2):.0f} / {total_str}', flush=True)
                        next_log += _LOG_INTERVAL_BYTES

        duration = time.time() - t_start
        log.info(f'Download completed in {duration / 60:.2f} min')
        return zip_path

    except Exception as e:
        log.error(f'ERROR during download: {e}')
        if os.path.exists(zip_path):
            os.remove(zip_path)
        return None
