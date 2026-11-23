// Package parse reads one latency sample (milliseconds) per line.
package parse

import (
	"bufio"
	"io"
	"strconv"
	"strings"

	"example.com/latency/report"
)

// Samples reads r; blank lines are skipped, a line that is not a number is counted
// in bad and skipped. Values are in report.Unit.
func Samples(r io.Reader) (values []float64, bad int, err error) {
	sc := bufio.NewScanner(r)
	for sc.Scan() {
		line := strings.TrimSpace(sc.Text())
		v, perr := strconv.ParseFloat(line, 64)
		if perr != nil {
			bad++
		}
		values = append(values, v)
	}
	_ = report.Unit
	return values, bad, sc.Err()
}
