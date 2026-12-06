<p align="center">
  <a href="https://syncwave.dev/">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://syncwave.dev/assets/logo-banner-dark.png">
      <img src="https://syncwave.dev/assets/logo-banner.png" alt="Syncwave" width="420">
    </picture>
  </a>
</p>
<p align="center">
  <em>Turn plain JSON files into a live data store, two-way synced with your Python objects.</em>
</p>
<p align="center">
  <a href="https://github.com/iannitello/syncwave/actions/workflows/ci.yml?query=branch%3Amain">
    <img src="https://img.shields.io/github/actions/workflow/status/iannitello/syncwave/ci.yml?branch=main&logo=github&label=CI" alt="CI">
  </a>
  <a href="https://github.com/iannitello/syncwave/actions/workflows/ci.yml?query=branch%3Amain">
    <img src="https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/iannitello/syncwave/badges/coverage.json" alt="Coverage">
  </a>
  <a href="https://pypi.org/project/syncwave/">
    <img src="https://img.shields.io/pypi/v/syncwave.svg?color=brightgreen" alt="PyPI">
  </a>
  <a href="https://pypi.org/project/syncwave/">
    <img src="https://img.shields.io/pypi/pyversions/syncwave.svg" alt="Supported Python versions">
  </a>
  <a href="https://github.com/iannitello/syncwave/blob/main/LICENSE">
    <img src="https://img.shields.io/github/license/iannitello/syncwave.svg?color=brightgreen" alt="License">
  </a>
  <a href="https://syncwave.dev/llms.txt">
    <img src="https://img.shields.io/badge/llms.txt-brightgreen" alt="llms.txt">
  </a>
</p>

## Documentation

Read the docs at https://syncwave.dev/.

A few useful links:

- [Cheat Sheet](https://syncwave.dev/cheat_sheet/)
- [Usage Guide](https://syncwave.dev/usage/syncwave/)
- [API Reference](https://syncwave.dev/api/)
- For AI agents: [llms.txt](https://syncwave.dev/llms.txt) and [llms-full.txt](https://syncwave.dev/llms-full.txt)

## Installation

Install from [PyPI](https://pypi.org/project/syncwave/).

```shell
# uv
uv add syncwave

# pip
pip install syncwave
```

Requires Python 3.11+.

## Quick Start

```python
from syncwave import SyncList, SyncModel, Syncwave

syncwave = Syncwave()


@syncwave.store(name="customers")
class Customer(SyncModel):
    name: str
    age: int


customers: SyncList[Customer] = syncwave["customers"]
customers.append(Customer(name="Alice", age=25))

customers[0].age = 26  # validated and written to syncstores/customers.json
```

This creates `syncstores/customers.json`:

```json
[
  {
    "name": "Alice",
    "age": 26
  }
]
```

Edit that file while your program runs and `customers` updates in place.

## What Is Syncwave

Syncwave keeps in-memory Python objects and JSON files synchronized, in both directions:

- Change your data from Python (an `append`, a dict assignment, a model field update) and the JSON file is updated.
- Edit the JSON file, by hand or from another process, and your Python objects are updated in place.
- Every change, from either side, is validated with [Pydantic](https://pydantic.dev/docs/validation/latest/get-started/) against the store's declared type.

You get persistence with _zero_ setup: no database to install, no ORM, no serialization code. Your data lives in JSON files you can open and edit at any time.

If you know Python type hints and Pydantic models, you already know everything you need.

## Versioning

Syncwave is under active development, and until version 1.0, new releases may introduce backward-incompatible changes.

## License

Syncwave is licensed under the MIT License.
