import os
from azure.storage.blob import BlobServiceClient
from azure.core.exceptions import ResourceNotFoundError
import logging
from aiflow.utils.audio_convert import pcm_to_wav
logger = logging.getLogger(__name__)

def _get_container_client():
    conn_str = os.getenv("AZURE_STORAGE_CONNECTION_STRING")
    container_name = os.getenv("AZURE_STORAGE_CONTAINER_NAME")

    if not conn_str or not container_name:
        return None

    try:
        blob_service_client = BlobServiceClient.from_connection_string(conn_str)
        return blob_service_client.get_container_client(container_name)
    except Exception as e:
        logger.warning(f"[_get_container_client ERROR] {e}")

        return None


def upload_voice(
    user_id: int,
    session_id: str,
    message_id: str,
    role: str,
    file_bytes: bytes,
    extension: str = "wav"
):
    container_client = _get_container_client()
    if container_client is None:
        return {
            "status": "failed",
            "error": "Azure storage is not configured"
        }

    try:
        blob_name = f"voices/{user_id}/{session_id}/{role}/{message_id}.{extension}"
        blob_client = container_client.get_blob_client(blob_name)
        base64_data= pcm_to_wav(file_bytes)
        blob_client.upload_blob(base64_data, overwrite=True)

        return {
            "status": "uploaded",
            "blob_name": blob_name,
            "url": blob_client.url
        }

    except Exception as e:
        logger.warning(f"[upload_voice ERROR] user_id={user_id}, session_id={session_id}, message_id={message_id}, Error: {e}")
        return {
            "status": "failed",
            "error": str(e)
        }


def download_voice(url):
    container_client = _get_container_client()
    if container_client is None:
        logger.info("[download_voice] Azure storage is not configured")
        return None

    try:
        blob_client = container_client.get_blob_client(url)

        if not blob_client.exists():
            logger.warning(f"[download_voice] Blob not found: {url}")
            return None

        stream = blob_client.download_blob()
        return stream.readall()

    except ResourceNotFoundError:
        logger.warning(f"[download_voice] Resource not found: {url}")
        return None

    except Exception as e:
        logger.warning(f"[download_voice ERROR] {url}, Error {e}")
        return None