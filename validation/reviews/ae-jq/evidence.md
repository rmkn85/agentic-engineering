# Evidence

Default `jq` pretty-prints indented multi-line JSON and repeats every long field name on every entry of a uniform record map (e.g., 22-column audit maps), emitting unrounded IEEE-754 floats and unbounded output lines into LLM context even after switching away from full-file reads. Requiring agents to hand-author `@tsv` + rounding boilerplate on every `jq` call invites inconsistency and token waste.
