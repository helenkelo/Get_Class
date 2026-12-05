from importlib import import_module


def create_adapter(spec: dict, browser, overrides: dict):
    module, name = spec["adapter"].split(":", 1)
    factory = getattr(import_module(module), name)
    adapter = factory(browser, {**spec.get("profile", {}), **overrides})
    required = ("login", "open", "state", "fields", "fill", "verify", "submit", "outcome", "screenshot")
    if not all(callable(getattr(adapter, method, None)) for method in required):
        raise TypeError("Adapter does not satisfy the platform contract")
    return adapter
