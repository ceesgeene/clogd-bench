<?php

declare(strict_types=1);

// Runs the benchmark scenarios against clogd/core and clogd/extended and writes the results as JSON.
//
//   php -d opcache.enable_cli=1 run.php [--scenarios=FILE] [--out=FILE] [--version=TEXT] [--quick]

require __DIR__ . '/vendor/autoload.php';

use Clogd\Config;
use Clogd\Extended\Profiles;
use Clogd\Extensions;
use Clogd\Filter;
use Clogd\Record;

/** A record of a scenario. */
final class BenchRecord implements Record
{
    /** @param array<string, string> $fields */
    public function __construct(
        private readonly string $channel,
        private readonly int $level,
        private readonly string $message,
        private readonly array $fields,
    ) {}

    public function channel(): string
    {
        return $this->channel;
    }

    public function level(): int
    {
        return $this->level;
    }

    public function message(): string
    {
        return $this->message;
    }

    public function template(): ?string
    {
        return null;
    }

    public function field(string $path): mixed
    {
        return $this->fields[$path] ?? null;
    }
}

/**
 * Times $batch, which runs an operation $n times, and returns nanoseconds per operation.
 *
 * The batch size is calibrated so that one round takes about $targetNs; the result is the median
 * and the fastest of $rounds rounds, after one round to warm up.
 *
 * @param \Closure(int): mixed $batch
 * @return array{ns_median: float, ns_min: float, iterations: int, rounds: int}
 */
function measure(\Closure $batch, int $targetNs, int $rounds): array
{
    $n = 1;
    while (true) {
        $t = hrtime(true);
        $batch($n);
        $elapsed = hrtime(true) - $t;
        if ($elapsed >= $targetNs / 8 || $n >= 1 << 30) {
            break;
        }
        $n *= 2;
    }
    $n = max(1, (int) ceil($n * $targetNs / max($elapsed, 1)));
    $batch($n);
    $times = [];
    for ($r = 0; $r < $rounds; $r++) {
        $t = hrtime(true);
        $batch($n);
        $times[] = (hrtime(true) - $t) / $n;
    }
    sort($times);
    return [
        'ns_median' => round($times[intdiv($rounds, 2)], 2),
        'ns_min' => round($times[0], 2),
        'iterations' => $n,
        'rounds' => $rounds,
    ];
}

/** Returns the processor model, or "" when the system does not tell. */
function cpu(): string
{
    $info = @file_get_contents('/proc/cpuinfo');
    if ($info !== false && preg_match('/^model name\s*:\s*(.+)$/m', $info, $m) === 1) {
        return trim($m[1]);
    }
    return '';
}

$options = getopt('', ['scenarios:', 'out:', 'version:', 'quick']);
$scenariosFile = (string) ($options['scenarios'] ?? dirname(__DIR__, 2) . '/scenarios/scenarios.json');
$out = (string) ($options['out'] ?? 'php://stdout');
$quick = isset($options['quick']);
$targetNs = $quick ? 5_000_000 : 100_000_000;
$rounds = $quick ? 3 : 7;

$scenarios = json_decode((string) file_get_contents($scenariosFile), true, flags: JSON_THROW_ON_ERROR)['scenarios'];

$results = [];
$failures = [];
foreach ($scenarios as $s) {
    $name = $s['name'];
    $extensions = $s['profiles'] === 'core' ? Extensions::none() : Profiles::all();
    $builder = Config::builder()->extensions($extensions);
    $env = $s['env'];
    $filter = $builder->build($env)->filter($s['sink']);
    if (!$filter instanceof Filter) {
        $failures[] = "$name: no filter for sink {$s['sink']}";
        continue;
    }

    $records = array_map(
        static fn(array $r): BenchRecord => new BenchRecord($r['channel'], $r['level'], $r['message'] ?? '', $r['fields'] ?? []),
        $s['records'],
    );

    // The decisions must be right before the timing counts.
    foreach ($records as $i => $r) {
        $expected = $s['records'][$i]['allowed'];
        $allows = $filter->allows($r);
        $may = $filter->mayAllow($r->level(), $r->channel());
        if ($allows !== $expected || ($allows && !$may)) {
            $failures[] = sprintf('%s: record %d (%s, %d): allows %s, mayAllow %s, expected %s', $name, $i, $r->channel(), $r->level(), var_export($allows, true), var_export($may, true), var_export($expected, true));
        }
    }
    $baseline = $s['baseline'] ?? null;
    if ($baseline !== null) {
        foreach ($records as $i => $r) {
            if (($r->level() >= ($baseline['channels'][$r->channel()] ?? $baseline['default'])) !== $s['records'][$i]['allowed']) {
                $failures[] = "$name: the baseline decides record $i differently";
            }
        }
    }

    // 64 records, repeated from the scenario's, so that $i & 63 picks one.
    $recs = [];
    $levels = [];
    $channels = [];
    for ($i = 0; $i < 64; $i++) {
        $recs[$i] = $records[$i % count($records)];
        $levels[$i] = $recs[$i]->level();
        $channels[$i] = $recs[$i]->channel();
    }

    $results[] = ['scenario' => $name, 'operation' => 'load'] + measure(static function (int $n) use ($builder, $env): void {
        for ($i = 0; $i < $n; $i++) {
            $builder->build($env);
        }
    }, $targetNs, $rounds);

    $results[] = ['scenario' => $name, 'operation' => 'allows'] + measure(static function (int $n) use ($filter, $recs): int {
        $k = 0;
        for ($i = 0; $i < $n; $i++) {
            if ($filter->allows($recs[$i & 63])) {
                $k++;
            }
        }
        return $k;
    }, $targetNs, $rounds);

    $results[] = ['scenario' => $name, 'operation' => 'may_allow'] + measure(static function (int $n) use ($filter, $levels, $channels): int {
        $k = 0;
        for ($i = 0; $i < $n; $i++) {
            if ($filter->mayAllow($levels[$i & 63], $channels[$i & 63])) {
                $k++;
            }
        }
        return $k;
    }, $targetNs, $rounds);

    if ($baseline !== null) {
        $map = $baseline['channels'];
        $default = $baseline['default'];
        $results[] = ['scenario' => $name, 'operation' => 'baseline'] + measure(static function (int $n) use ($map, $default, $levels, $channels): int {
            $k = 0;
            for ($i = 0; $i < $n; $i++) {
                if ($levels[$i & 63] >= ($map[$channels[$i & 63]] ?? $default)) {
                    $k++;
                }
            }
            return $k;
        }, $targetNs, $rounds);
    }

    gc_collect_cycles();
    $before = memory_get_usage();
    $config = $builder->build($env);
    $results[] = ['scenario' => $name, 'operation' => 'memory', 'bytes' => memory_get_usage() - $before];
    unset($config);
}

if ($failures !== []) {
    fwrite(STDERR, "Wrong decisions, so no timings:\n  " . implode("\n  ", $failures) . "\n");
    exit(1);
}

$opcache = function_exists('opcache_get_status') ? opcache_get_status(false) : false;
$jit = is_array($opcache) && ($opcache['jit']['on'] ?? false);
$document = [
    'format' => 1,
    'implementation' => 'clogd-php',
    'language' => 'PHP',
    'version' => (string) ($options['version'] ?? 'unknown'),
    'runtime' => sprintf('PHP %s, OPcache %s, JIT %s', PHP_VERSION, is_array($opcache) ? 'on' : 'off', $jit ? 'on' : 'off'),
    // As Rust names them: linux, macos, windows; x86_64, aarch64.
    'machine' => trim(strtolower(PHP_OS_FAMILY === 'Darwin' ? 'macos' : PHP_OS_FAMILY) . ' ' . (php_uname('m') === 'arm64' ? 'aarch64' : php_uname('m')) . ', ' . cpu(), ', '),
    'date' => gmdate('Y-m-d\TH:i:s\Z'),
    'quick' => $quick,
    'results' => $results,
];
file_put_contents($out, json_encode($document, JSON_PRETTY_PRINT | JSON_UNESCAPED_SLASHES | JSON_THROW_ON_ERROR) . "\n");
