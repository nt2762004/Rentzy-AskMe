"""Excel tooling stays out of chat workers until an Excel import is requested."""

from pathlib import Path
import subprocess
import sys


def test_importing_excel_service_does_not_load_pandas():
    result = subprocess.run(
        [sys.executable, '-c', "import sys; import app.services.extractor; assert 'pandas' not in sys.modules"],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stderr


def test_excel_import_still_extracts_training_rows(tmp_path):
    import pandas as pd
    from app.services.extractor import ExcelDataExtractor

    path = tmp_path / 'training.xlsx'
    pd.DataFrame([{
        'Record ID': 'test-policy', 'Intent': 'Policy', 'Sub-intent': 'Rental',
        'User utterance': 'How to rent?', 'Canonical answer': 'Contact the showroom.',
    }]).to_excel(path, sheet_name='Training Data', index=False)
    documents = ExcelDataExtractor(str(path)).extract_documents()
    assert len(documents) == 1
    assert documents[0].metadata.record_id == 'test-policy'
    assert documents[0].metadata.answer == 'Contact the showroom.'
