import pytest

from ethhealth.storage import bucket_name


def test_bucket_name():
    assert bucket_name("s3://lakehouse") == "lakehouse"
    assert bucket_name("s3a://lake/prefix") == "lake"


def test_bucket_name_rejects_local_paths():
    with pytest.raises(ValueError):
        bucket_name("./data/lake")
