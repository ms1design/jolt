/**
 * Bundle entry: ONE ES-module file registering BOTH cards
 * (`jolt-device-card` + `jolt-cluster-card`) — the HACS dashboard
 * resource `dist/jolt-ha-card.js` loads this once (single-file
 * lib build, lit bundled in, no runtime deps beyond it).
 */

import "./jolt-cluster-card";
import "./jolt-device-card";