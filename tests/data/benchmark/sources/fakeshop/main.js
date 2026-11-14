const express = require('express');
const routes = require('./shop/routes');

express().use(routes);
