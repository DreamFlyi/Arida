# Third-party components

Runtime and Agent dependency versions are recorded in uv.lock and package-lock.json.
The portable package includes a dependency inventory and available upstream license files
under third-party/. No license ownership is claimed over these components.

| Component | Upstream | License |
| --- | --- | --- |
| MCP Python SDK | https://github.com/modelcontextprotocol/python-sdk | MIT |
| Frida | https://github.com/frida/frida | See the Frida distribution's license files |
| frida-java-bridge 7.0.13 | https://github.com/frida/frida-java-bridge | LGPL-2.0 WITH WxWindows-exception-3.1 (npm metadata) |
| buffer | https://github.com/feross/buffer | MIT |
| base64-js | https://github.com/beatgammit/base64-js | MIT |
| ieee754 | https://github.com/feross/ieee754 | BSD-3-Clause |
| esbuild (build only) | https://github.com/evanw/esbuild | MIT |
| python-zeroconf | https://github.com/python-zeroconf/python-zeroconf | LGPL-2.1-or-later |

The Java bridge is bundled without upstream source modifications. Its installed npm source,
and the source/license files of its bundled buffer dependencies, are included in portable
packages under third-party/agent-source/. The bridge build command is in package.json.
ADB and Android Platform Tools are not distributed in this package. The arm64 Android
`frida-server` supplied in the project root is copied unchanged into the portable package and
is the default file used by the `frida_server` deploy operation. It is an upstream Frida binary;
its license terms remain those of Frida. Keyboard helper APKs are not distributed.

Optional local reference checkouts of the original ADB MCP and Frida MCP projects
retain their upstream MIT notices. They are separate from the Arida repository.
