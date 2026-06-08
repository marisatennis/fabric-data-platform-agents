"""Source-to-target mapper (#56413).

Logical model + source schemas -> bronze/silver/gold mapping files that the build
suite's MappingParser consumes. The discovery->build bridge. Not yet implemented.
"""


class SourceToTargetMapper:  # pragma: no cover - skeleton
    def run(self, *args, **kwargs):
        raise NotImplementedError("Source-to-target mapper is ticketed under #56413, not yet built.")
