// latency prints a summary of data/latency.txt: go run .
package main

import (
	"fmt"
	"os"

	"example.com/latency/report"
)

func main() {
	text, err := report.FromFile("data/latency.txt")
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	fmt.Print(text)
}
