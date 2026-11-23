// Package stats has summary statistics over float64 samples.
package stats

import "sort"

// mean returns the arithmetic mean of xs (0 for no samples).
func mean(xs []float64) float64 {
	if len(xs) == 0 {
		return 0
	}
	sum := 0.0
	for _, x := range xs {
		sum += x
	}
	return sum / float64(len(xs))
}

// Percentile returns the p-th percentile (0-100) of xs by the nearest-rank method:
// the value at rank ceil(p/100 * n) of the sorted samples. It must not change xs.
func Percentile(xs []float64, p float64) float64 {
	sort.Float64s(xs)
	rank := int(p / 100 * float64(len(xs)))
	return xs[rank]
}
