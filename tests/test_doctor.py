from zayona.doctor import OK, WARN, estimate_model_vram_gb, estimate_vram_check, parse_gpu_csv_line


def test_parse_gpu_csv_line():
    name, total, used = parse_gpu_csv_line("NVIDIA GeForce RTX 3050 Laptop GPU, 6144, 512")
    assert name == "NVIDIA GeForce RTX 3050 Laptop GPU"
    assert total == 6.0
    assert used == 0.5


def test_estimate_model_vram_gb_parses_size_from_tag():
    assert estimate_model_vram_gb("qwen3.5:4b") == 3.4
    assert estimate_model_vram_gb("llama3.1:8b") == 5.8
    assert estimate_model_vram_gb("mixtral:8x7b") is None or isinstance(estimate_model_vram_gb("mixtral:8x7b"), float)


def test_estimate_model_vram_gb_unparseable_returns_none():
    assert estimate_model_vram_gb("my-custom-model") is None


def test_estimate_vram_check_ok_when_plenty_of_free_memory():
    check = estimate_vram_check("RTX 3050, 6144, 1024", "qwen3.5:4b")
    assert check.status == OK
    assert "qwen3.5:4b" in check.detail


def test_estimate_vram_check_warns_when_model_does_not_fit():
    check = estimate_vram_check("GTX 1050, 2048, 100", "llama3.1:70b")
    assert check.status == WARN
    assert "CPU" in check.hint


def test_estimate_vram_check_ok_when_size_cannot_be_estimated():
    check = estimate_vram_check("RTX 3050, 6144, 1024", "my-custom-model")
    assert check.status == OK
    assert "could not estimate" in check.detail
