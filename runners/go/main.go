// Command clogd-bench runs the benchmark scenarios against clogd-go and writes the results as
// JSON.
//
//	go build -o clogd-bench . && ./clogd-bench [--scenarios=FILE] [--out=FILE] [--version=TEXT] [--quick]
package main

import (
	"encoding/json"
	"fmt"
	"math"
	"os"
	"runtime"
	"sort"
	"strings"
	"time"

	clogd "github.com/clogd/clogd-go"
)

type scenarios struct {
	Scenarios []scenario `json:"scenarios"`
}

type scenario struct {
	Name     string            `json:"name"`
	Profiles string            `json:"profiles"`
	Sink     string            `json:"sink"`
	Env      map[string]string `json:"env"`
	Records  []*record         `json:"records"`
	Baseline *baseline         `json:"baseline"`
}

type baseline struct {
	Default  int            `json:"default"`
	Channels map[string]int `json:"channels"`
}

// record is a record of a scenario, and a clogd.Record.
type record struct {
	C       string            `json:"channel"`
	L       int               `json:"level"`
	M       string            `json:"message"`
	F       map[string]string `json:"fields"`
	Allowed bool              `json:"allowed"`
}

func (r *record) Channel() string          { return r.C }
func (r *record) Level() int               { return r.L }
func (r *record) Message() string          { return r.M }
func (r *record) Template() (string, bool) { return "", false }
func (r *record) Field(path string) (any, bool) {
	v, ok := r.F[path]
	return v, ok
}

type timing struct {
	Scenario   string  `json:"scenario"`
	Operation  string  `json:"operation"`
	NsMedian   float64 `json:"ns_median"`
	NsMin      float64 `json:"ns_min"`
	Iterations int     `json:"iterations"`
	Rounds     int     `json:"rounds"`
}

type memory struct {
	Scenario  string `json:"scenario"`
	Operation string `json:"operation"`
	Bytes     int64  `json:"bytes"`
}

// sink keeps every result alive, so no loop is optimised away.
var sink int

// measure times batch, which runs an operation n times, and returns nanoseconds per operation.
// The batch size is calibrated so that one round takes about targetNs; the result is the median
// and the fastest of rounds rounds, after one round to warm up.
func measure(scenario, operation string, batch func(n int), targetNs float64, rounds int) timing {
	n := 1
	var elapsed float64
	for {
		t := time.Now()
		batch(n)
		elapsed = float64(time.Since(t).Nanoseconds())
		if elapsed >= targetNs/8 || n >= 1<<30 {
			break
		}
		n *= 2
	}
	n = max(1, int(math.Ceil(float64(n)*targetNs/max(elapsed, 1))))
	batch(n)
	times := make([]float64, rounds)
	for r := range times {
		t := time.Now()
		batch(n)
		times[r] = float64(time.Since(t).Nanoseconds()) / float64(n)
	}
	sort.Float64s(times)
	return timing{scenario, operation, round2(times[rounds/2]), round2(times[0]), n, rounds}
}

func round2(v float64) float64 { return math.Round(v*100) / 100 }

// heldBytes returns the heap a loaded configuration holds: the average over 1000 kept ones, so
// that the granularity of the heap statistics does not dominate.
func heldBytes(load func() *clogd.Config) int64 {
	var before, after runtime.MemStats
	runtime.GC()
	runtime.ReadMemStats(&before)
	kept := make([]*clogd.Config, 1000)
	for i := range kept {
		kept[i] = load()
	}
	runtime.GC()
	runtime.ReadMemStats(&after)
	runtime.KeepAlive(kept)
	return max(0, (int64(after.HeapAlloc)-int64(before.HeapAlloc))/int64(len(kept)))
}

// machine names the system and architecture as the other runners do: linux, macos, windows;
// x86_64, aarch64.
func machine() string {
	system := map[string]string{"darwin": "macos"}[runtime.GOOS]
	if system == "" {
		system = runtime.GOOS
	}
	arch := map[string]string{"amd64": "x86_64", "arm64": "aarch64"}[runtime.GOARCH]
	if arch == "" {
		arch = runtime.GOARCH
	}
	if info, err := os.ReadFile("/proc/cpuinfo"); err == nil {
		for _, line := range strings.Split(string(info), "\n") {
			if model, ok := strings.CutPrefix(line, "model name"); ok {
				if _, cpu, ok := strings.Cut(model, ":"); ok && strings.TrimSpace(cpu) != "" {
					return fmt.Sprintf("%s %s, %s", system, arch, strings.TrimSpace(cpu))
				}
			}
		}
	}
	return system + " " + arch
}

func main() {
	scenariosFile := "../../scenarios/scenarios.json"
	out, version, quick := "", "unknown", false
	for _, arg := range os.Args[1:] {
		name, value, _ := strings.Cut(arg, "=")
		switch name {
		case "--scenarios":
			scenariosFile = value
		case "--out":
			out = value
		case "--version":
			version = value
		case "--quick":
			quick = true
		default:
			fmt.Fprintf(os.Stderr, "Unknown argument %s\n", arg)
			os.Exit(2)
		}
	}
	targetNs, rounds := 1e8, 7
	if quick {
		targetNs, rounds = 5e6, 3
	}

	text, err := os.ReadFile(scenariosFile)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	var doc scenarios
	if err := json.Unmarshal(text, &doc); err != nil {
		fmt.Fprintf(os.Stderr, "The scenario format: %v\n", err)
		os.Exit(1)
	}

	var results []any
	var failures []string
	for _, s := range doc.Scenarios {
		name := s.Name
		var env []string
		for k, v := range s.Env {
			env = append(env, k+"="+v)
		}
		sort.Strings(env)
		opts := clogd.Options{}
		if s.Profiles == "core" {
			opts.Profiles = []clogd.Profile{clogd.ProfileCore}
		}
		load := func() *clogd.Config {
			config, err := clogd.Load(env, opts)
			if err != nil {
				return nil
			}
			return config
		}
		config, err := clogd.Load(env, opts)
		if err != nil {
			failures = append(failures, fmt.Sprintf("%s: %v", name, err))
			continue
		}
		filter, ok := config.Filter(s.Sink)
		if !ok {
			failures = append(failures, fmt.Sprintf("%s: no filter for sink %s", name, s.Sink))
			continue
		}

		// The decisions must be right before the timing counts.
		for i, r := range s.Records {
			allows := filter.Allows(r)
			may := filter.MayAllow(r.L, r.C)
			if allows != r.Allowed || (allows && !may) {
				failures = append(failures, fmt.Sprintf("%s: record %d (%s, %d): allows %v, may_allow %v, expected %v",
					name, i, r.C, r.L, allows, may, r.Allowed))
			}
		}
		if b := s.Baseline; b != nil {
			for i, r := range s.Records {
				threshold, ok := b.Channels[r.C]
				if !ok {
					threshold = b.Default
				}
				if (r.L >= threshold) != r.Allowed {
					failures = append(failures, fmt.Sprintf("%s: the baseline decides record %d differently", name, i))
				}
			}
		}

		// Measured before the timings, whose garbage would add to the noise of the heap statistics.
		held := memory{name, "memory", heldBytes(load)}

		// 64 records, repeated from the scenario's, so that i & 63 picks one.
		var recs [64]clogd.Record
		var levels [64]int
		var channels [64]string
		for i := range recs {
			r := s.Records[i%len(s.Records)]
			recs[i], levels[i], channels[i] = r, r.L, r.C
		}

		results = append(results, measure(name, "load", func(n int) {
			for i := 0; i < n; i++ {
				if c := load(); c != nil {
					sink += len(c.Sinks())
				}
			}
		}, targetNs, rounds))
		results = append(results, measure(name, "allows", func(n int) {
			for i := 0; i < n; i++ {
				if filter.Allows(recs[i&63]) {
					sink++
				}
			}
		}, targetNs, rounds))
		results = append(results, measure(name, "may_allow", func(n int) {
			for i := 0; i < n; i++ {
				if filter.MayAllow(levels[i&63], channels[i&63]) {
					sink++
				}
			}
		}, targetNs, rounds))
		if b := s.Baseline; b != nil {
			results = append(results, measure(name, "baseline", func(n int) {
				for i := 0; i < n; i++ {
					threshold, ok := b.Channels[channels[i&63]]
					if !ok {
						threshold = b.Default
					}
					if levels[i&63] >= threshold {
						sink++
					}
				}
			}, targetNs, rounds))
		}
		results = append(results, held)
	}

	if len(failures) > 0 {
		fmt.Fprintf(os.Stderr, "Wrong decisions, so no timings:\n  %s\n", strings.Join(failures, "\n  "))
		os.Exit(1)
	}

	document := struct {
		Format         int    `json:"format"`
		Implementation string `json:"implementation"`
		Language       string `json:"language"`
		Version        string `json:"version"`
		Runtime        string `json:"runtime"`
		Machine        string `json:"machine"`
		Date           string `json:"date"`
		Quick          bool   `json:"quick"`
		Results        []any  `json:"results"`
	}{1, "clogd-go", "Go", version, "Go " + strings.TrimPrefix(runtime.Version(), "go"), machine(),
		time.Now().UTC().Format(time.RFC3339), quick, results}
	encoded, err := json.MarshalIndent(document, "", "  ")
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	encoded = append(encoded, '\n')
	if out == "" {
		os.Stdout.Write(encoded)
	} else if err := os.WriteFile(out, encoded, 0o644); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	if sink < 0 {
		fmt.Fprintln(os.Stderr, sink) // never: the use makes the results observable
	}
}
