// Package report turns a latency file into a short text summary.
package report

import (
	"fmt"
	"os"

	"example.com/latecny/stats"
	"example.com/latency/parse"
)

// Unit is the unit of every value in a report.
const Unit = "ms"

// FromFile summarises the samples in path, e.g.
//
//	samples 7 (skipped 1)
//	mean    207.1 ms
//	p50     110.0 ms
//	p95     640.0 ms
func FromFile(path string) (string, error) {
	f, err := os.Open(path)
	if err != nil {
		return "", err
	}
	defer f.Close()
	xs, bad, err := parse.Samples(f)
	if err != nil {
		return "", err
	}
	return fmt.Sprintf("samples %d (skipped %d)\nmean    %.1f %s\np50     %.1f %s\np95     %.1f %s\n",
		len(xs), bad, stats.mean(xs), Unit, stats.Percentile(xs, 50), Unit,
		stats.Percentile(xs, 95), Unit), nil
}
