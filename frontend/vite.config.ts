import { defineConfig } from "vitest/config";

// The card is served as ONE ES module from /jolt/jolt-ha-card.js (no import
// map, no npm resolver in the browser), so lit is bundled in. BSD-3-Clause
// requires the full copyright notice, conditions and disclaimer in binary
// redistributions — carry them in the bundle itself so every shipped copy
// (integration www/, release asset, HACS install) stays compliant.
const THIRD_PARTY_NOTICES = `Copyright (c) 2017 Google LLC. All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this
   list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.

3. Neither the name of the copyright holder nor the names of its
   contributors may be used to endorse or promote products derived from
   this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.`;

const BUNDLE_BANNER = `/*!
 * jolt-ha-card — MIT License, Copyright (c) 2026 Mieszko Syty (see LICENSE).
 * Bundles lit (BSD-3-Clause):
${THIRD_PARTY_NOTICES}
 */`;

// HACS custom-card convention: a single ES-module bundle (the resource is
// registered with `type: module` in Lovelace); lit is bundled in, no runtime
// deps beyond it.
export default defineConfig({
  build: {
    target: "es2022",
    minify: "esbuild",
    sourcemap: false,
    reportCompressedSize: true,
    lib: {
      entry: "src/index.ts",
      formats: ["es"],
      fileName: () => "jolt-ha-card.js",
    },
    rollupOptions: {
      output: { banner: BUNDLE_BANNER },
    },
  },
  test: {
    environment: "happy-dom",
    include: ["src/**/*.test.ts"],
  },
});
