import { boot, $ } from "./core.js";
import { mountClaims } from "./claims.js";

const user = await boot();
$("#back").href = user.role === "admin" ? "/admin#claims" : "/app#claims";
await mountClaims($("#claims"), user);
