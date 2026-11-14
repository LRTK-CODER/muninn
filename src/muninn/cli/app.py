import typer

app = typer.Typer(name="muninn", no_args_is_help=True)


@app.callback()
def main() -> None:
    pass
