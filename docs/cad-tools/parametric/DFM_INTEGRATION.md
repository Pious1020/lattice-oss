# DFM and DFA integration

The feature kernel separates observed or explicitly declared CAD facts from
manufacturing conclusions.

`FeatureExecutionResult.dfm_facts` records only facts such as:

- declared process candidates, material, and tolerances;
- declared shell-wall, fillet, and chamfer values;
- hole type, diameter, axis, termination, and declared fastener standard;
- thread diameter, pitch, length, handedness, and modeled/cosmetic status;
- feature counts and pattern instance count;
- candidate feature/approach axes and whether accessibility was actually
  measured.

Unknown conclusions remain `null`. In particular, the kernel does not infer
that complexity is unnecessary, that support/undercuts are required, or that a
tool path is accessible merely from a feature name.

`tool_accessibility` and `support_undercut` are structured `not_evaluated`
records. They preserve candidate axes and machine-readable reason codes, while
stating that no approach-envelope clearance, occlusion, process, build
orientation, or pull-direction analysis was run. Feature count and type counts
remain the factual complexity inputs; the kernel leaves any
`unnecessary_complexity` conclusion unset.

The separate `dfma_evaluation` is produced by the public
`dfma.evaluate_dfma` API. The adapter passes only measured or explicit fields,
keeps missing booleans unknown, stores the evaluator's structured statuses, and
does not duplicate the DFMA rule database in CAD generation.

## Source rationale

The supplied DFM course document informed which facts are useful, without
turning general guidance into fabricated geometry conclusions:

- pages 2-3 connect tolerances, geometry, material, and process capability and
  recommend standardization and the widest functional tolerance;
- page 4 and page 8 motivate part-count facts and the three questions for
  determining whether a separate part is necessary;
- page 11 motivates tracking unnecessary features, part/fastener variety, and
  standard hardware declarations;
- page 12 motivates self-location and adjustment facts;
- pages 13-14 motivate explicit access, visibility, and handling evidence;
- pages 14-15 motivate mistake-proofing, symmetry/asymmetry, and single-axis
  assembly facts.

Those pages are design guidance, not proof that a generated feature is easy to
manufacture. Rules in `packages/dfma` decide `pass`, `fail`, or
`not_evaluated` from available evidence.

## Evidence ownership

CadQuery/OpenCascade and cad-runner own geometry measurements. `cad_generation`
owns the facts adapter. `packages/dfma` owns policy/rules and findings. The
provider exposes both artifacts so downstream clients can show which statement
is a measurement and which is an evaluation.
