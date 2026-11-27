import typer

from muninn.cli.auth import auth_app
from muninn.cli.project import project_app
from muninn.cli.run import node_app, run_app
from muninn.cli.spend import spend_app

app = typer.Typer(name="muninn", no_args_is_help=True)
app.add_typer(auth_app)
app.add_typer(project_app)
app.add_typer(run_app)
app.add_typer(node_app)
app.add_typer(spend_app)

try:
    from muninn.cli.bench import bench_app
except ModuleNotFoundError as error:
    if error.name != "benchmarks":
        raise
else:
    app.add_typer(bench_app)


@app.callback()
def main() -> None:
    pass
