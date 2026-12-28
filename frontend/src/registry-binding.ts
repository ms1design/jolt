/**
 * Lit `ReactiveController` owning the entity-registry fetch that role
 * binding consumes (b11).
 *
 * The live frontend's `hass.entities` carries no `unique_id` (display
 * entries), so the registry arrives over WS (`loadEntityRegistry`) — once
 * per CONNECTION, keyed on `hass.connection` identity (the `hass` object
 * itself is rebuilt on every state push; connection-less hosts fall back to
 * keying on the object). Elements embed one field:
 *
 * ```ts
 * private _registry = new RegistryBindingController(this, () => this._hass);
 * ```
 *
 * and read `this._registry.registry` (undefined until the fetch lands —
 * resolvers then fall back to `hass.entities`). Failure semantics: a
 * missing `callWS` pins the connection (permanent fallback); a thrown one
 * unpins it, so a later update — state-push cadence, no timers — retries.
 * A connection flip mid-fetch lets only the newest generation land.
 */

import type { ReactiveController, ReactiveElement } from "lit";
import { loadEntityRegistry, type EntityRegistry } from "./ha-data";
import type { HassLike } from "./types";

export class RegistryBindingController implements ReactiveController {
  private readonly _host: ReactiveElement;
  private readonly _getHass: () => HassLike | undefined;
  /** Connection the current/fetched registry belongs to. */
  private _connection: object | undefined;
  /** Monotonic fetch generation — a stale connection's result is dropped. */
  private _generation = 0;
  private _registry: EntityRegistry | undefined;

  constructor(host: ReactiveElement, getHass: () => HassLike | undefined) {
    host.addController(this);
    this._host = host;
    this._getHass = getHass;
  }

  /** Registry entries; undefined until a fetch lands for this connection. */
  get registry(): EntityRegistry | undefined {
    return this._registry;
  }

  /** Lit hook: runs in the host's update, before its render. */
  hostUpdate(): void {
    const hass = this._getHass();
    if (hass === undefined) return;
    const connection = hass.connection ?? (hass as object);
    if (connection === this._connection) return;
    this._connection = connection;
    const generation = ++this._generation;
    void loadEntityRegistry(hass).then((entries) => {
      if (generation !== this._generation) return; // newer fetch owns the field
      if (entries === null) {
        // No callWS ⇒ permanent fallback; a thrown call ⇒ retry later by
        // unpinning (the next update refetches).
        if (hass.callWS !== undefined) this._connection = undefined;
        return;
      }
      this._registry = entries;
      this._host.requestUpdate();
    });
  }
}
