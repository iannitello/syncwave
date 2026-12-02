---
description: Public exports and API overview for the syncwave Python library.
---

# Overview

Everything in Syncwave's public API is exported from the top-level `syncwave` package (`from syncwave import ...`).

## Public Exports

- **Entry point**
  - [`Syncwave`](./syncwave/#syncwave.Syncwave): manages stores and their JSON files.
- **Collections**
  - [`SyncCollection`](./sync_collections/#syncwave.SyncCollection): virtual base class of the reactive collections.
  - [`SyncDict`](./sync_collections/#syncwave.SyncDict): reactive counterpart of `dict`.
  - [`SyncList`](./sync_collections/#syncwave.SyncList): reactive counterpart of `list`.
  - [`SyncSet`](./sync_collections/#syncwave.SyncSet): reactive counterpart of `set`.
- **Models**
  - [`SyncModel`](./sync_model/#syncwave.SyncModel): reactive counterpart of `pydantic.BaseModel`.
  - [`SyncRoot`](./sync_model/#syncwave.SyncRoot): reactive counterpart of `pydantic.RootModel`.
  - [`sync_dataclass`](./sync_model/#syncwave.sync_dataclass): decorator that creates a reactive Pydantic dataclass.
  - [`is_sync_dataclass`](./sync_model/#syncwave.is_sync_dataclass): checks whether a class was decorated with `sync_dataclass`.
- **Reactivity**
  - [`Reactive`](./reactive/#syncwave.Reactive): base class of all reactive types (except reactive dataclasses).
  - [`SyncState`](./reactive/#syncwave.SyncState): enum of lifecycle states (`INERT`, `LIVE`, `DEAD`).
- **Errors**
  - [`DeadReferenceError`](./errors/#syncwave.DeadReferenceError): raised when using a reactive object removed from its store.

Internal helpers that appear in type signatures (`void` as the omitted-default sentinel, `SyncDataclass` as a typing protocol) are not exported at runtime.
