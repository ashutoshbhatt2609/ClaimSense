import { boot, $ } from "./core.js";
import { mountClaims } from "./claims.js";

const user = await boot();
$("#back").href = "/app#claims";
await mountClaims($("#claims"), user, true);        // own claims only; HR decides in the HR portal
