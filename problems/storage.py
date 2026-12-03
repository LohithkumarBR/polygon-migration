"""
Storage provider abstraction for test case uploads.

The provider is chosen with the STORAGE_PROVIDER setting (see .env.example).
Supported values: ``azure`` (default) and ``s3``.

Every backend stores objects under the same layout:
    test_cases/<db_problem_id>/<NN>        test input
    test_cases/<db_problem_id>/<NN>.a      expected output
    test_cases/<db_problem_id>/custom_checker[.exe|.cpp]
"""
import logging

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

logger = logging.getLogger(__name__)

SUPPORTED_PROVIDERS = ('azure', 's3')

PROVIDER_LABELS = {
    'azure': 'Azure Blob Storage',
    's3': 'Amazon S3',
}


class BaseStorage:
    """Interface every storage backend implements."""

    def upload_blob(self, name, data):
        """Stores ``data`` (bytes) under the object key ``name``, replacing any existing object."""
        raise NotImplementedError

    def empty_blob(self, db_problem_id):
        """Deletes every object stored for the given database problem id."""
        raise NotImplementedError

    def upload_test_case(self, db_problem_id, test_number, input_data, output_data):
        """Uploads one test case as an input object and an answer object."""
        base = f"test_cases/{db_problem_id}/{test_number:02d}"
        self.upload_blob(base, input_data.encode('utf-8'))
        self.upload_blob(f"{base}.a", output_data.encode('utf-8'))


class AzureStorage(BaseStorage):
    """Azure Blob Storage backend (wraps the existing AzureBlobManager)."""

    def __init__(self, account_url, tenant_id, client_id, username, password, container_name):
        from .AzureTestcase import AzureBlobManager
        self.container_name = container_name
        self._manager = AzureBlobManager(
            account_url=account_url,
            tenant_id=tenant_id,
            client_id=client_id,
            username=username,
            password=password,
        )

    def upload_blob(self, name, data):
        client = self._manager.blob_service_client.get_blob_client(
            container=self.container_name, blob=name
        )
        client.upload_blob(data, overwrite=True)

    def empty_blob(self, db_problem_id):
        self._manager.empty_blob(self.container_name, db_problem_id)

    def upload_test_case(self, db_problem_id, test_number, input_data, output_data):
        self._manager.upload_test_case(
            self.container_name, db_problem_id, test_number, input_data, output_data
        )


def get_storage_provider():
    """Returns the configured provider name, lower-cased."""
    return (getattr(settings, 'STORAGE_PROVIDER', None) or 'azure').strip().lower()


def get_storage_label():
    """Human readable name of the configured provider, for messages and buttons."""
    provider = get_storage_provider()
    return PROVIDER_LABELS.get(provider, provider)


def _require(names):
    missing = [n for n in names if not getattr(settings, n, None)]
    if missing:
        raise ImproperlyConfigured(
            f"STORAGE_PROVIDER={get_storage_provider()} requires these settings: {', '.join(missing)}"
        )


def get_storage():
    """
    Builds the storage backend selected by STORAGE_PROVIDER.

    Raises:
        ImproperlyConfigured: for an unknown provider or missing credentials.
    """
    provider = get_storage_provider()

    if provider == 'azure':
        _require([
            'AZURE_STORAGE_ACCOUNT_URL', 'AZURE_TENANT_ID', 'AZURE_CLIENT_ID',
            'AZURE_USERNAME', 'AZURE_PASSWORD', 'AZURE_CONTAINER_NAME',
        ])
        return AzureStorage(
            account_url=settings.AZURE_STORAGE_ACCOUNT_URL,
            tenant_id=settings.AZURE_TENANT_ID,
            client_id=settings.AZURE_CLIENT_ID,
            username=settings.AZURE_USERNAME,
            password=settings.AZURE_PASSWORD,
            container_name=settings.AZURE_CONTAINER_NAME,
        )

    if provider == 's3':
        _require(['AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY', 'AWS_REGION', 'AWS_S3_BUCKET_NAME'])
        from .S3Testcase import S3Storage
        return S3Storage(
            bucket_name=settings.AWS_S3_BUCKET_NAME,
            region_name=settings.AWS_REGION,
            access_key_id=settings.AWS_ACCESS_KEY_ID,
            secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
            endpoint_url=getattr(settings, 'AWS_S3_ENDPOINT_URL', None) or None,
        )

    raise ImproperlyConfigured(
        f"Unknown STORAGE_PROVIDER '{provider}'. Supported: {', '.join(SUPPORTED_PROVIDERS)}"
    )
