"""Checks on this deployment's own tracked config.

Generic config validation is tested in opencontext-core. These pin the
files this repo ships -- config.yaml and the two tfvars files -- because
the limits they must respect belong to this deployment, not to the core.
"""

import json
import re
from pathlib import Path

from core.validators import get_enabled_plugin_config, load_and_validate_config

REPO_ROOT = Path(__file__).resolve().parent.parent


def _config():
    return load_and_validate_config(str(REPO_ROOT / "config.yaml"))


class TestTimeoutLadder:
    """The three timeouts must nest: plugin HTTP < Lambda < API Gateway.

    REST API Gateway's integration timeout is a hard, non-adjustable 29s.
    A Lambda allowed to outlive it keeps running after the client already
    got a 504; a plugin HTTP timeout longer than the Lambda's means a hung
    upstream kills the Lambda mid-flight instead of surfacing as a readable
    tool error.
    """

    API_GATEWAY_CEILING = 29

    def test_plugin_timeout_sits_under_lambda_under_gateway(self):
        config = _config()
        _name, plugin = get_enabled_plugin_config(config)
        lambda_timeout = config["aws"]["lambda_timeout"]
        plugin_timeout = plugin["timeout"]

        assert lambda_timeout < self.API_GATEWAY_CEILING, (
            f"aws.lambda_timeout {lambda_timeout}s is not under API Gateway's "
            f"hard {self.API_GATEWAY_CEILING}s integration timeout"
        )
        assert plugin_timeout < lambda_timeout, (
            f"plugin timeout {plugin_timeout}s must sit under "
            f"aws.lambda_timeout {lambda_timeout}s"
        )

    def test_tfvars_agree_with_config(self):
        """main.tf reads aws.lambda_timeout from config.yaml FIRST, so the
        tfvars value is dead unless that key is removed -- keep them equal
        so a rollback of either file cannot silently reopen the gap."""
        config_timeout = _config()["aws"]["lambda_timeout"]
        for env in ("prod", "staging"):
            tfvars = (REPO_ROOT / "terraform" / "aws" / f"{env}.tfvars").read_text(
                "utf-8"
            )
            match = re.search(r"^lambda_timeout\s*=\s*(\d+)", tfvars, re.MULTILINE)
            assert match, f"{env}.tfvars has no lambda_timeout"
            assert int(match.group(1)) == config_timeout, (
                f"{env}.tfvars lambda_timeout {match.group(1)} != "
                f"config.yaml {config_timeout}"
            )


class TestEnvVarBudget:
    """The whole config ships to the Lambda as the OPENCONTEXT_CONFIG env
    var (terraform/aws/main.tf serializes it with jsonencode). AWS caps the
    total size of a function's environment variables at 4KB; blowing it
    fails the deploy with an opaque Terraform error. This config is small
    enough to stay on the env var as long as `instructions` is kept short.
    """

    AWS_ENV_LIMIT = 4096
    MARGIN = 512

    def test_serialized_config_fits_in_lambda_env_with_margin(self):
        # json.dumps' default separators are a little roomier than
        # Terraform's jsonencode, so this overestimates: the safe direction.
        size = len(json.dumps(_config()).encode("utf-8"))
        assert size <= self.AWS_ENV_LIMIT - self.MARGIN, (
            f"config.yaml serializes to {size} bytes; the Lambda env-var "
            f"budget is {self.AWS_ENV_LIMIT} and this test keeps "
            f"{self.MARGIN} bytes of headroom. Trim `instructions` or "
            f"move to a packaged config file."
        )
