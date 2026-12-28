// Runs the benchmark scenarios against clogd-java and writes the results as JSON.
//
//   javac -d out $(find ../../implementations/clogd-java/clogd/src/main/java -name '*.java') Bench.java
//   java -cp out Bench [--scenarios=FILE] [--out=FILE] [--version=TEXT] [--quick]

import io.github.clogd.Config;
import io.github.clogd.ConfigException;
import io.github.clogd.Filter;
import io.github.clogd.LogRecord;
import io.github.clogd.Profile;
import java.io.IOException;
import java.lang.management.ManagementFactory;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.EnumSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Optional;
import java.util.function.IntConsumer;
import java.util.function.Supplier;

public final class Bench {
    /** Keeps every result alive, so no loop is optimised away. */
    static volatile long sink;

    /** A record of a scenario. */
    record BenchRecord(String channel, int level, String message, Map<String, Object> fields) implements LogRecord {
        @Override
        public Optional<String> template() {
            return Optional.empty();
        }

        @Override
        public Object field(String path) {
            Object v = fields.get(path);
            return v == null ? MISSING : v;
        }
    }

    /**
     * Times batch, which runs an operation n times, and returns nanoseconds per operation. The batch size is calibrated
     * so that one round takes about targetNs; the result is the median and the fastest of rounds rounds, after one
     * round to warm up.
     */
    static Map<String, Object> measure(IntConsumer batch, double targetNs, int rounds) {
        int n = 1;
        long elapsed;
        while (true) {
            long t = System.nanoTime();
            batch.accept(n);
            elapsed = System.nanoTime() - t;
            if (elapsed >= targetNs / 8 || n >= 1 << 30) {
                break;
            }
            n *= 2;
        }
        n = (int) Math.max(1, Math.min(Integer.MAX_VALUE, Math.ceil(n * targetNs / Math.max(elapsed, 1))));
        batch.accept(n);
        double[] times = new double[rounds];
        for (int r = 0; r < rounds; r++) {
            long t = System.nanoTime();
            batch.accept(n);
            times[r] = (double) (System.nanoTime() - t) / n;
        }
        Arrays.sort(times);
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("ns_median", round2(times[rounds / 2]));
        out.put("ns_min", round2(times[0]));
        out.put("iterations", n);
        out.put("rounds", rounds);
        return out;
    }

    static double round2(double v) {
        return Math.round(v * 100) / 100.0;
    }

    /**
     * The heap a loaded configuration holds: the average over 1000 kept ones, because one is far below the noise of the
     * heap statistics.
     */
    static long heldBytes(Supplier<Config> load) {
        Runtime rt = Runtime.getRuntime();
        gc();
        long before = rt.totalMemory() - rt.freeMemory();
        Config[] kept = new Config[1000];
        for (int i = 0; i < kept.length; i++) {
            kept[i] = load.get();
        }
        gc();
        long after = rt.totalMemory() - rt.freeMemory();
        sink += kept[kept.length - 1].sinks().size();
        return Math.max(0, (after - before) / kept.length);
    }

    static void gc() {
        for (int i = 0; i < 3; i++) {
            System.gc();
        }
    }

    /** The system and architecture as the other runners name them: linux, macos, windows; x86_64, aarch64. */
    static String machine() {
        String os = System.getProperty("os.name").toLowerCase(Locale.ROOT);
        String system = os.startsWith("mac") ? "macos" : os.startsWith("windows") ? "windows" : os.replace(' ', '_');
        String arch = switch (System.getProperty("os.arch")) {
            case "amd64", "x86_64" -> "x86_64";
            case "aarch64", "arm64" -> "aarch64";
            default -> System.getProperty("os.arch");
        };
        try {
            for (String line : Files.readAllLines(Path.of("/proc/cpuinfo"))) {
                if (line.startsWith("model name") && line.contains(":")) {
                    return system + " " + arch + ", " + line.substring(line.indexOf(':') + 1).strip();
                }
            }
        } catch (IOException e) {
            // no CPU name
        }
        return system + " " + arch;
    }

    @SuppressWarnings("unchecked")
    public static void main(String[] args) throws IOException {
        String scenariosFile = "../../scenarios/scenarios.json";
        String out = null;
        String version = "unknown";
        boolean quick = false;
        for (String arg : args) {
            String[] kv = arg.split("=", 2);
            switch (kv[0]) {
                case "--scenarios" -> scenariosFile = kv[1];
                case "--out" -> out = kv[1];
                case "--version" -> version = kv[1];
                case "--quick" -> quick = true;
                default -> {
                    System.err.println("Unknown argument " + arg);
                    System.exit(2);
                }
            }
        }
        double targetNs = quick ? 5e6 : 1e8;
        int rounds = quick ? 3 : 7;

        Map<String, Object> doc = (Map<String, Object>) Json.parse(Files.readString(Path.of(scenariosFile)));
        List<Object> results = new ArrayList<>();
        List<String> failures = new ArrayList<>();
        for (Object o : (List<Object>) doc.get("scenarios")) {
            Map<String, Object> s = (Map<String, Object>) o;
            String name = (String) s.get("name");
            Map<String, String> env = new LinkedHashMap<>();
            ((Map<String, Object>) s.get("env")).forEach((k, v) -> env.put(k, (String) v));
            boolean core = "core".equals(s.get("profiles"));
            Supplier<Config> load = () -> {
                Config.Builder b = Config.builder().env(env);
                if (core) {
                    b.profiles(EnumSet.of(Profile.CORE));
                }
                return b.build();
            };
            Config config;
            try {
                config = load.get();
            } catch (ConfigException e) {
                failures.add(name + ": " + e.getMessage());
                continue;
            }
            Filter filter = config.filter((String) s.get("sink")).orElse(null);
            if (filter == null) {
                failures.add(name + ": no filter for sink " + s.get("sink"));
                continue;
            }
            List<Map<String, Object>> raw = (List<Map<String, Object>>) (List<?>) s.get("records");
            List<BenchRecord> records = new ArrayList<>();
            for (Map<String, Object> r : raw) {
                Map<String, Object> fields = (Map<String, Object>) r.getOrDefault("fields", Map.of());
                records.add(new BenchRecord((String) r.get("channel"), ((Long) r.get("level")).intValue(),
                        (String) r.getOrDefault("message", ""), fields));
            }

            // The decisions must be right before the timing counts.
            for (int i = 0; i < records.size(); i++) {
                BenchRecord r = records.get(i);
                boolean expected = (Boolean) raw.get(i).get("allowed");
                boolean allows = filter.allows(r);
                boolean may = filter.mayAllow(r.level(), r.channel());
                if (allows != expected || (allows && !may)) {
                    failures.add(name + ": record " + i + " (" + r.channel() + ", " + r.level() + "): allows " + allows
                            + ", mayAllow " + may + ", expected " + expected);
                }
            }
            Map<String, Object> baseline = (Map<String, Object>) s.get("baseline");
            Map<String, Integer> thresholds = new java.util.HashMap<>();
            int fallback = 0;
            if (baseline != null) {
                ((Map<String, Object>) baseline.get("channels")).forEach((k, v) -> thresholds.put(k, ((Long) v).intValue()));
                fallback = ((Long) baseline.get("default")).intValue();
                for (int i = 0; i < records.size(); i++) {
                    BenchRecord r = records.get(i);
                    if ((r.level() >= thresholds.getOrDefault(r.channel(), fallback)) != (Boolean) raw.get(i).get("allowed")) {
                        failures.add(name + ": the baseline decides record " + i + " differently");
                    }
                }
            }

            // Measured before the timings, whose garbage would add to the noise of the heap statistics.
            Map<String, Object> memory = new LinkedHashMap<>();
            memory.put("scenario", name);
            memory.put("operation", "memory");
            memory.put("bytes", heldBytes(load));

            // 64 records, repeated from the scenario's, so that i & 63 picks one.
            BenchRecord[] recs = new BenchRecord[64];
            int[] levels = new int[64];
            String[] channels = new String[64];
            for (int i = 0; i < 64; i++) {
                recs[i] = records.get(i % records.size());
                levels[i] = recs[i].level();
                channels[i] = recs[i].channel();
            }

            results.add(timing(name, "load", measure(n -> {
                long k = 0;
                for (int i = 0; i < n; i++) {
                    k += load.get().sinks().size();
                }
                sink += k;
            }, targetNs, rounds)));
            results.add(timing(name, "allows", measure(n -> {
                long k = 0;
                for (int i = 0; i < n; i++) {
                    if (filter.allows(recs[i & 63])) {
                        k++;
                    }
                }
                sink += k;
            }, targetNs, rounds)));
            results.add(timing(name, "may_allow", measure(n -> {
                long k = 0;
                for (int i = 0; i < n; i++) {
                    if (filter.mayAllow(levels[i & 63], channels[i & 63])) {
                        k++;
                    }
                }
                sink += k;
            }, targetNs, rounds)));
            if (baseline != null) {
                int base = fallback;
                results.add(timing(name, "baseline", measure(n -> {
                    long k = 0;
                    for (int i = 0; i < n; i++) {
                        if (levels[i & 63] >= thresholds.getOrDefault(channels[i & 63], base)) {
                            k++;
                        }
                    }
                    sink += k;
                }, targetNs, rounds)));
            }
            results.add(memory);
        }

        if (!failures.isEmpty()) {
            System.err.println("Wrong decisions, so no timings:\n  " + String.join("\n  ", failures));
            System.exit(1);
        }

        Map<String, Object> document = new LinkedHashMap<>();
        document.put("format", 1);
        document.put("implementation", "clogd-java");
        document.put("language", "Java");
        document.put("version", version);
        document.put("runtime", "Java " + System.getProperty("java.version") + " ("
                + ManagementFactory.getRuntimeMXBean().getVmName() + ")");
        document.put("machine", machine());
        document.put("date", Instant.now().truncatedTo(ChronoUnit.SECONDS).toString());
        document.put("quick", quick);
        document.put("results", results);
        String text = Json.write(document, "") + "\n";
        if (out == null) {
            System.out.print(text);
        } else {
            Files.writeString(Path.of(out), text, StandardCharsets.UTF_8);
        }
        if (sink == Long.MIN_VALUE) {
            System.err.println(sink); // never: the use makes the results observable
        }
    }

    static Map<String, Object> timing(String scenario, String operation, Map<String, Object> measured) {
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("scenario", scenario);
        out.put("operation", operation);
        out.putAll(measured);
        return out;
    }

    /** A small JSON reader and writer: objects keep their order, numbers are Long or Double. */
    static final class Json {
        private final String s;
        private int i;

        private Json(String s) {
            this.s = s;
        }

        static Object parse(String text) {
            return new Json(text).value();
        }

        private Object value() {
            space();
            char c = s.charAt(i);
            switch (c) {
                case '{' -> {
                    Map<String, Object> out = new LinkedHashMap<>();
                    i++;
                    space();
                    if (s.charAt(i) == '}') {
                        i++;
                        return out;
                    }
                    while (true) {
                        space();
                        String key = string();
                        space();
                        i++; // :
                        out.put(key, value());
                        space();
                        if (s.charAt(i++) == '}') {
                            return out;
                        }
                    }
                }
                case '[' -> {
                    List<Object> out = new ArrayList<>();
                    i++;
                    space();
                    if (s.charAt(i) == ']') {
                        i++;
                        return out;
                    }
                    while (true) {
                        out.add(value());
                        space();
                        if (s.charAt(i++) == ']') {
                            return out;
                        }
                    }
                }
                case '"' -> {
                    return string();
                }
                case 't' -> {
                    i += 4;
                    return Boolean.TRUE;
                }
                case 'f' -> {
                    i += 5;
                    return Boolean.FALSE;
                }
                case 'n' -> {
                    i += 4;
                    return null;
                }
                default -> {
                    int start = i;
                    while (i < s.length() && "+-0123456789.eE".indexOf(s.charAt(i)) >= 0) {
                        i++;
                    }
                    String n = s.substring(start, i);
                    return n.matches("-?[0-9]+") ? (Object) Long.valueOf(n) : (Object) Double.valueOf(n);
                }
            }
        }

        private String string() {
            i++; // the opening quote
            StringBuilder b = new StringBuilder();
            while (true) {
                char c = s.charAt(i++);
                if (c == '"') {
                    return b.toString();
                }
                if (c != '\\') {
                    b.append(c);
                    continue;
                }
                char e = s.charAt(i++);
                switch (e) {
                    case 'n' -> b.append('\n');
                    case 't' -> b.append('\t');
                    case 'r' -> b.append('\r');
                    case 'b' -> b.append('\b');
                    case 'f' -> b.append('\f');
                    case 'u' -> {
                        b.append((char) Integer.parseInt(s.substring(i, i + 4), 16));
                        i += 4;
                    }
                    default -> b.append(e);
                }
            }
        }

        private void space() {
            while (i < s.length() && Character.isWhitespace(s.charAt(i))) {
                i++;
            }
        }

        @SuppressWarnings("unchecked")
        static String write(Object v, String indent) {
            if (v instanceof Map<?, ?> m) {
                if (m.isEmpty()) {
                    return "{}";
                }
                String inner = indent + "  ";
                List<String> parts = new ArrayList<>();
                ((Map<String, Object>) m).forEach((k, x) -> parts.add(inner + quote(k) + ": " + write(x, inner)));
                return "{\n" + String.join(",\n", parts) + "\n" + indent + "}";
            }
            if (v instanceof List<?> l) {
                if (l.isEmpty()) {
                    return "[]";
                }
                String inner = indent + "  ";
                List<String> parts = new ArrayList<>();
                for (Object x : l) {
                    parts.add(inner + write(x, inner));
                }
                return "[\n" + String.join(",\n", parts) + "\n" + indent + "]";
            }
            if (v instanceof String str) {
                return quote(str);
            }
            return String.valueOf(v);
        }

        private static String quote(String s) {
            StringBuilder b = new StringBuilder("\"");
            for (char c : s.toCharArray()) {
                switch (c) {
                    case '"' -> b.append("\\\"");
                    case '\\' -> b.append("\\\\");
                    case '\n' -> b.append("\\n");
                    case '\t' -> b.append("\\t");
                    case '\r' -> b.append("\\r");
                    default -> {
                        if (c < 0x20) {
                            b.append(String.format("\\u%04x", (int) c));
                        } else {
                            b.append(c);
                        }
                    }
                }
            }
            return b.append('"').toString();
        }
    }
}
