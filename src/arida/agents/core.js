"use strict";

const hooks = new Map();
const traces = new Set();
let sequence = 0;

function withJava(fn) {
    return new Promise((resolve, reject) => {
        if (typeof Java === "undefined" || !Java.available) {
            reject(new Error("Java runtime is unavailable"));
            return;
        }
        Java.perform(() => {
            try { resolve(fn()); } catch (error) { reject(error); }
        });
    });
}

function moduleByName(name) {
    return Process.getModuleByName(name);
}

function safeString(value) {
    try { return String(value); } catch (_) { return "<unprintable>"; }
}

function javaClass(name, loader) {
    if (!loader) return Java.use(name);
    let factory = null;
    Java.enumerateClassLoaders({
        onMatch(value) {
            if (safeString(value) === loader) factory = Java.ClassFactory.get(value);
        },
        onComplete() {}
    });
    if (!factory) throw new Error("ClassLoader not found");
    return factory.use(name);
}

function hexBytes(hex) {
    if (!/^(?:[0-9a-f]{2})*$/i.test(hex)) throw new Error("Expected even-length hexadecimal data");
    return hex.match(/../g)?.map(x => parseInt(x, 16)) || [];
}

function limitedSender(maxPerSecond) {
    let second = 0, count = 0, dropped = 0;
    return event => {
        const now = Math.floor(Date.now() / 1000);
        if (now !== second) { second = now; count = 0; }
        if (count++ >= maxPerSecond) { dropped++; return; }
        send({ ...event, dropped });
        dropped = 0;
    };
}

rpc.exports = {
    async evaluate(code) { return await (0, eval)(code); },
    capabilities() {
        return { arch: Process.arch, platform: Process.platform, pointerSize: Process.pointerSize,
            pageSize: Process.pageSize, pid: Process.id,
            java: typeof Java !== "undefined" && Java.available };
    },
    modules() { return Process.enumerateModules(); },
    exports(name) { return moduleByName(name).enumerateExports(); },
    imports(name) { return moduleByName(name).enumerateImports(); },
    symbols(name) { return moduleByName(name).enumerateSymbols(); },
    threads() { return Process.enumerateThreads(); },
    ranges(protection) { return Process.enumerateRanges(protection || "r--"); },
    read(address, length) {
        if (length < 0 || length > 1024 * 1024) throw new Error("Read up to 1 MiB per call");
        return ptr(address).readByteArray(length);
    },
    write(address, hex) {
        const bytes = hexBytes(hex);
        ptr(address).writeByteArray(bytes);
        return { written: bytes.length };
    },
    protect(address, size, protection) { return Memory.protect(ptr(address), size, protection); },
    scan(address, size, pattern, limit = 100) {
        return new Promise((resolve, reject) => {
            const results = [];
            Memory.scan(ptr(address), size, pattern, {
                onMatch(address, size) {
                    results.push({ address: address.toString(), size });
                    if (results.length >= limit) return "stop";
                },
                onError(reason) { reject(new Error(reason)); },
                onComplete() { resolve(results); }
            });
        });
    },
    call(address, returnType, argumentTypes, args) {
        const fn = new NativeFunction(ptr(address), returnType, argumentTypes);
        const result = fn(...args.map((x, i) => argumentTypes[i] === "pointer" ? ptr(x) : x));
        return returnType === "pointer" ? result.toString() : result;
    },
    hookNative(address, argumentCount = 4, backtrace = false, rate = 100) {
        if (argumentCount < 0 || argumentCount > 32) throw new Error("argumentCount must be 0..32");
        const id = "native-" + (++sequence);
        const emit = limitedSender(rate);
        const listener = Interceptor.attach(ptr(address), {
            onEnter(args) {
                this.values = Array.from({ length: argumentCount }, (_, i) => args[i].toString());
                this.trace = backtrace ? Thread.backtrace(this.context, Backtracer.ACCURATE)
                    .map(x => DebugSymbol.fromAddress(x).toString()) : undefined;
            },
            onLeave(value) {
                emit({ type: "native.call", hook: id, tid: this.threadId, args: this.values,
                    result: value.toString(), backtrace: this.trace });
            }
        });
        hooks.set(id, () => listener.detach());
        return { hook_id: id };
    },
    classes() { return withJava(() => Java.enumerateLoadedClassesSync()); },
    loaders() {
        return withJava(() => {
            const values = [];
            Java.enumerateClassLoaders({ onMatch: x => values.push(safeString(x)), onComplete() {} });
            return values;
        });
    },
    methods(name, loader = "") {
        return withJava(() => javaClass(name, loader).class.getDeclaredMethods().map(safeString));
    },
    javaCall(name, method, args = [], overload = [], loader = "") {
        return withJava(() => {
            const klass = javaClass(name, loader);
            const fn = klass[method].overload(...overload);
            return safeString(fn.call(klass, ...args));
        });
    },
    instances(name, limit = 20) {
        return withJava(() => new Promise(resolve => {
            const values = [];
            Java.choose(name, {
                onMatch(instance) {
                    values.push(safeString(instance));
                    if (values.length >= limit) return "stop";
                },
                onComplete() { resolve(values); }
            });
        }));
    },
    hookJava(name, method, overload = null, loader = "", rate = 100) {
        return withJava(() => {
            const klass = javaClass(name, loader);
            const methods = overload === null ? klass[method].overloads : [klass[method].overload(...overload)];
            const id = "java-" + (++sequence);
            const emit = limitedSender(rate);
            const old = methods.map(fn => fn.implementation);
            methods.forEach(fn => {
                fn.implementation = function (...args) {
                    try {
                        const result = fn.apply(this, args);
                        emit({ type: "java.call", hook: id, class: name, method,
                            args: args.map(safeString), result: safeString(result) });
                        return result;
                    } catch (error) {
                        emit({ type: "java.exception", hook: id, error: safeString(error) });
                        throw error;
                    }
                };
            });
            hooks.set(id, () => withJava(() => methods.forEach((fn, i) => { fn.implementation = old[i]; })));
            return { hook_id: id, overloads: methods.length };
        });
    },
    async unhook(id) {
        const dispose = hooks.get(id);
        if (!dispose) throw new Error("Hook not found");
        await dispose();
        hooks.delete(id);
        return { removed: id };
    },
    hooks() { return Array.from(hooks.keys()); },
    trace(threadId) {
        if (traces.has(threadId)) throw new Error("Thread is already traced");
        Stalker.follow(threadId, { events: { call: true }, onCallSummary(summary) {
            send({ type: "stalker.summary", threadId, summary });
        } });
        traces.add(threadId);
        return { threadId };
    },
    stopTrace(threadId) {
        Stalker.unfollow(threadId);
        traces.delete(threadId);
        Stalker.garbageCollect();
        return { stopped: threadId };
    }
};
