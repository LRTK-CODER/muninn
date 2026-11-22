const express = require("express");
const app = express();

app.get("/books", (req, res) => {
  res.json([]);
});

app.get("/books/:id", (req, res) => {
  res.json({ id: req.params.id });
});

app.post("/login", (req, res) => {
  res.json({ token: req.body.username });
});

app.listen(3000);
