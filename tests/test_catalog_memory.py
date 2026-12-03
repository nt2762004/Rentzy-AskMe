"""Cache memory reductions preserve metadata snapshots and complete recall."""

from types import SimpleNamespace

import numpy as np
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.models.product_visual_fingerprint import ProductVisualFingerprint
from app.services.catalog_fingerprint import CatalogFingerprintService, CatalogProductMetadata
from app.services import catalog_visual_retrieval as recall


def test_recall_shares_equal_strings_but_keeps_newer_database_fields(monkeypatch):
    cached = CatalogProductMetadata(
        product_id='product-1', product_name='A long catalog product name',
        brand_id='brand-1', brand_name='Catalog brand', category='Dress',
        detail_url='https://example.com/product-1', primary_image_url='https://example.com/image.png',
        image_urls=(), description='A detailed description stored once in the fingerprint cache.',
        rental_price=100, sale_price=None,
    )
    service = CatalogFingerprintService()
    service._products_by_id = {cached.product_id: cached}
    service._loaded = True
    monkeypatch.setattr(recall, 'catalog_fingerprint_service', service)
    description_copy = cached.description.encode().decode()
    assert description_copy == cached.description and description_copy is not cached.description
    row = SimpleNamespace(
        product_id=cached.product_id, product_name=cached.product_name,
        brand_id=cached.brand_id, brand_name=cached.brand_name, category=cached.category,
        image_url=cached.primary_image_url, primary_image_url=cached.primary_image_url,
        detail_url=cached.detail_url, description=description_copy,
        rental_price=200, sale_price=None, content_sha256='hash', image_role='primary',
    )
    payload = recall.CatalogVisualRetrievalService._row_payload(row)
    assert payload['description'] is cached.description
    assert payload['rental_price'] == 200
    row.description = 'A newer authoritative database description'
    payload = recall.CatalogVisualRetrievalService._row_payload(row)
    assert payload['description'] == row.description
    assert cached.description != row.description
    service.invalidate()
    assert service.reuse_product_strings(payload) == payload


def test_streamed_metadata_retains_all_products_and_search_results(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'catalog.db').as_posix()}")
    ProductVisualFingerprint.__table__.create(engine)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(recall, 'SessionLocal', sessions)
    monkeypatch.setattr(settings, 'CATALOG_FINGERPRINT_LOAD_BATCH_SIZE', 1)
    monkeypatch.setattr(settings, 'CATALOG_RETRIEVAL_IMAGES_PER_PRODUCT', 1)
    monkeypatch.setattr(settings, 'CATALOG_RETRIEVAL_DIMENSION', 2)
    monkeypatch.setattr(settings, 'CATALOG_RETRIEVAL_ENABLED', True)
    monkeypatch.setattr(recall, 'catalog_fingerprint_service', CatalogFingerprintService())
    try:
        with sessions() as db:
            for i in range(3):
                for role in ['alternate', 'primary']:
                    db.add(ProductVisualFingerprint(
                        product_id=str(i), product_name=f'Product {i}', image_url=f'https://example.com/{i}/{role}',
                        image_role=role, content_sha256=f'{i}-{role}', perceptual_hashes='[]',
                        description=f'Full description {i}', rental_price=100 + i, is_active=True,
                    ))
            db.commit()
        vectors = {
            '0-primary': np.array([1., 0.], dtype=np.float32),
            '1-primary': np.array([0., 1.], dtype=np.float32),
            '2-primary': np.array([.6, .8], dtype=np.float32),
        }
        provider = SimpleNamespace(
            iter_many=lambda hashes: ((key, vectors[key]) for key in hashes),
            embed=lambda *args, **kwargs: vectors['1-primary'],
        )
        service = recall.CatalogVisualRetrievalService()
        monkeypatch.setattr(service, '_provider', lambda: provider)
        status = service.reload_from_cache()
        assert status['ready'] and status['coverage'] == 1.0
        assert status['matrix_vectors'] == status['matrix_products'] == 3
        results = service.search(b'query', top_k=3)
        assert [candidate.product['product_id'] for candidate in results] == ['1', '2', '0']
        assert results[0].product['description'] == 'Full description 1'
        assert results[0].product['rental_price'] == 101
        assert results[0].matched_image_url.endswith('/1/primary')
    finally:
        engine.dispose()
