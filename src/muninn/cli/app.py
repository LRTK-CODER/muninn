import typer

from muninn.cli.project import project_app

app = typer.Typer(name="muninn", no_args_is_help=True)
app.add_typer(project_app)


@app.callback()
def main() -> None:
    pass
