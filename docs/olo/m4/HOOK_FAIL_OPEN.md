# Hermes `pre_tool_call` fail-open: reproduction, impact on Olo, proposed core fix

Status 2026-12-01. No Hermes core file is changed: the Olo core-diff guard forbids it. This page records the defect for the Hermes maintainers and why Olo's business-agent boundary does not depend on it.

## The defect (Hermes core)

Two call sites catch an exception raised by the hook *machinery* (not by a callback) and let the tool run:

- `model_tools._pre_dispatch_guards`: `except Exception as _hook_err: logger.debug(...)`, then the call proceeds with `block_message = None`. This is the path for direct `handle_function_call` callers: `execute_code` RPC, the session kernel, the MCP bridge, connector batches and plugin `dispatch_tool`.
- `agent.tool_executor._pre_tool_block`: `except Exception: return None, ref.args`. Its docstring says "Hook failures never block". This is the agent loop's path.

An exception inside a **callback** is different: Hermes reports it as a block. That has been verified for the Olo guard.

## Reproduction

`tests/olo/test_business_agent_profile.py::test_reproduction_the_hook_layer_fails_open_on_direct_dispatch`:
1. Use a business profile with the pre-M4 unrestricted config.
2. Call `model_tools.handle_function_call("read_file", {"path": <olo.db>})`. The Olo guard blocks it.
3. Make `hermes_cli.plugins._dispatch_pre_tool_call_hooks` raise.
4. Repeat the same call. It returns the database dump.

## Why the Olo business profile is not exposed

- **The agent loop's name check runs before any hook and fails closed.** In a restricted profile the agent is offered only `olo_customer_context`. Every other tool name is refused by `agent/turn_tool_validation.py` ("Unknown tool"), which has no exception path that lets a call through. `test_a_broken_hook_layer_still_refuses_prohibited_tools_in_a_restricted_session` breaks the hook machinery and shows that `terminal` and `read_file` are still refused, nothing runs, and `olo_customer_context` still answers.
- **The fail-open path is not reachable from the restricted profile.** Direct `handle_function_call` callers are reached only through tools the profile does not offer (`execute_code`, connectors, MCP, delegation).
- **The OS boundary holds even if a prohibited tool ran.** Any such tool would run as the business's OS user, which cannot read the executor's credential or store, or forge an approval (`test_executor_isolation.py`).

So, for Olo, the guard is defence in depth. Prohibited tools fail closed through the offered-tools check, and the write credential is protected by the OS. The guard alone does **not** fail closed when the hook machinery itself fails.

## Proposed minimal core patch (for Hermes, not applied)

Fail closed when the machinery raises *and* at least one `pre_tool_call` callback is registered. With no policy hook registered, behaviour is unchanged.

```diff
--- a/model_tools.py
+++ b/model_tools.py
@@ def _pre_dispatch_guards(...)
-        except Exception as _hook_err:
-            logger.debug("pre_tool_call hook error: %s", _hook_err)
+        except Exception as _hook_err:
+            from hermes_cli.plugins import has_hook
+            if has_hook("pre_tool_call"):
+                logger.warning("pre_tool_call dispatch failed; blocking %s: %s", function_name, _hook_err)
+                block_message = f"Blocked: tool policy hooks failed ({type(_hook_err).__name__})"
+            else:
+                logger.debug("pre_tool_call hook error: %s", _hook_err)
--- a/agent/tool_executor.py
+++ b/agent/tool_executor.py
@@ def _pre_tool_block(agent, ref)
-    except Exception:
-        return None, ref.args
+    except Exception as exc:
+        from hermes_cli.plugins import has_hook
+        if has_hook("pre_tool_call"):
+            return f"Blocked: tool policy hooks failed ({type(exc).__name__})", ref.args
+        return None, ref.args
```

`hermes_cli.plugins.has_hook` already exists. The reproduction test above becomes the regression test, with its last assertion inverted.
