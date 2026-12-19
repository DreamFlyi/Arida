# Built-in agent RPC

Load with `frida_agent_load`, then call `frida_rpc` using its `script_id`.
Call `frida_exports` to discover the actual method names. Addresses are hex strings.

| Method | Positional args | Result |
| --- | --- | --- |
| capabilities | [] | Process ABI, PID, page size, Java availability |
| evaluate | [javascript] | Awaited result; explicit globalThis assignments persist |
| modules | [] | Loaded modules |
| exports / imports / symbols | [moduleName] | Module details |
| threads | [] | Thread list |
| ranges | [protection] | Memory ranges, e.g. r-- |
| read | [address, length] | Up to 1 MiB, returned as base64 by the host |
| write | [address, hexadecimalBytes] | Written byte count |
| protect | [address, size, protection] | Memory protection change |
| scan | [address, size, pattern, limit=100] | Asynchronous bounded match list |
| call | [address, returnType, argumentTypes, args] | NativeFunction result |
| hookNative | [address, argumentCount=4, backtrace=false, rate=100] | Hook ID |
| classes | [] | Loaded Java classes |
| loaders | [] | ClassLoader descriptions |
| methods | [className, loader=""] | Declared methods |
| javaCall | [className, method, args=[], overload=[], loader=""] | Static method result as string |
| instances | [className, limit=20] | Instance descriptions |
| hookJava | [className, method, overload=null, loader="", rate=100] | Hook ID; null selects all overloads |
| hooks | [] | Managed hook IDs |
| unhook | [hookId] | Remove one hook |
| trace | [threadId] | Start Stalker call summaries |
| stopTrace | [threadId] | Stop Stalker and collect resources |

Use `event_read` for hook messages, exceptions, binary send payloads and Stalker summaries.
Hook rate limits apply per hook. Message queues report dropped counts. RPC failures do not
automatically retry writes or calls. A timeout terminates that endpoint's worker and invalidates
all its handles; reconnect and reattach before continuing.

`evaluate` awaits returned Promises. Java asynchronous code should return a Promise resolved
inside `Java.perform`. Custom scripts can use all APIs available in the installed Frida version.
The bundled Java bridge is prepended by default; pass java_bridge=false for native-only scripts.
Built-in javaCall handles static calls; custom scripts can retain Java instances and invoke them.
