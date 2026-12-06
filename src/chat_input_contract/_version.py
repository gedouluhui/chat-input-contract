"""Single source of the runtime version string.

Kept in its own module so ``capture`` can import it without creating a cycle with the
package ``__init__``, and so a version bump touches exactly one place in the source tree.
"""

__version__ = '0.2.3'
