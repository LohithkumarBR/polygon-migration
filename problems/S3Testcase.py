import logging

from .storage import BaseStorage

logger = logging.getLogger(__name__)


class S3Storage(BaseStorage):
    """
    Amazon S3 backend. Also works with S3-compatible services (MinIO, Cloudflare R2)
    when ``endpoint_url`` is set.

    Unlike the Azure manager, errors are not swallowed: a failed upload or delete
    raises, so the migration is reported as failed instead of succeeding silently.
    """

    def __init__(self, bucket_name, region_name=None, access_key_id=None,
                 secret_access_key=None, endpoint_url=None, client=None):
        """
        Args:
            bucket_name (str): Target bucket.
            region_name (str): AWS region, e.g. us-east-1.
            access_key_id (str): Access key id.
            secret_access_key (str): Secret access key.
            endpoint_url (str, optional): Custom endpoint for S3-compatible services.
            client (optional): A pre-built boto3 S3 client (used by tests).
        """
        self.bucket_name = bucket_name
        if client is not None:
            self._client = client
            return

        import boto3  # imported here so Azure-only installs do not need boto3
        from botocore.config import Config

        config_kwargs = {}
        if endpoint_url:
            # S3-compatible services (Backblaze B2, Cloudflare R2, MinIO, Supabase) need
            # path-style URLs and may reject the optional checksums newer botocore adds.
            config_kwargs['s3'] = {'addressing_style': 'path'}
            config_kwargs['request_checksum_calculation'] = 'when_required'
            config_kwargs['response_checksum_validation'] = 'when_required'
        try:
            config = Config(**config_kwargs)
        except TypeError:  # older botocore without the checksum options
            config_kwargs.pop('request_checksum_calculation', None)
            config_kwargs.pop('response_checksum_validation', None)
            config = Config(**config_kwargs)

        self._client = boto3.client(
            's3',
            region_name=region_name,
            aws_access_key_id=access_key_id,
            aws_secret_access_key=secret_access_key,
            endpoint_url=endpoint_url,
            config=config,
        )
        logger.info("S3 client created for bucket %s", bucket_name)

    def upload_blob(self, name, data):
        self._client.put_object(Bucket=self.bucket_name, Key=name, Body=data)
        logger.info("Uploaded s3://%s/%s (%d bytes)", self.bucket_name, name, len(data))

    def empty_blob(self, db_problem_id):
        prefix = f"test_cases/{db_problem_id}/"
        paginator = self._client.get_paginator('list_objects_v2')
        deleted = 0
        for page in paginator.paginate(Bucket=self.bucket_name, Prefix=prefix):
            keys = [{'Key': obj['Key']} for obj in page.get('Contents', [])]
            if not keys:
                continue
            self._client.delete_objects(
                Bucket=self.bucket_name, Delete={'Objects': keys, 'Quiet': True}
            )
            deleted += len(keys)
        logger.info("Deleted %d objects under s3://%s/%s", deleted, self.bucket_name, prefix)
